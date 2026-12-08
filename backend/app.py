import os
import re
import requests
import boto3
import jwt
from jwt import PyJWKClient
from boto3.dynamodb.conditions import Key
from flask import Flask, request, jsonify
from flask_cors import CORS
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
CORS(app)

dynamodb = boto3.resource("dynamodb", region_name=os.getenv("AWS_REGION", "us-east-1"))
teams_table = dynamodb.Table("PremScoresTeams")
matches_table = dynamodb.Table("PremScoresMatches")
favorites_table = dynamodb.Table("PremScoresFavorites")
ratings_table = dynamodb.Table("PremScoresRatings")

COGNITO_REGION = os.getenv("AWS_REGION", "us-east-1")
COGNITO_USER_POOL_ID = os.getenv("COGNITO_USER_POOL_ID", "")
COGNITO_CLIENT_ID = os.getenv("COGNITO_CLIENT_ID", "2mh9909jv88nuc20ok224i8ggg")
COGNITO_DOMAIN = os.getenv("COGNITO_DOMAIN", "https://us-east-12261lilpv.auth.us-east-1.amazoncognito.com")
COGNITO_REDIRECT_URI = os.getenv("COGNITO_REDIRECT_URI", "https://d23jlebrzve8mn.cloudfront.net/index.html")

JWKS_URL = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}/.well-known/jwks.json"
jwks_client = PyJWKClient(JWKS_URL) if COGNITO_USER_POOL_ID else None

SAFE_NOTE_PATTERN = re.compile(r"^[a-zA-Z0-9\s.,!?'-]{0,120}$")


def get_authenticated_user():
    """Verifies the Cognito JWT in the Authorization header and returns user claims."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer ") or not jwks_client:
        return None

    token = auth_header.split(" ", 1)[1].strip()
    try:
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=COGNITO_CLIENT_ID,
        )
        return {"userId": claims["sub"], "email": claims.get("email", "User")}
    except jwt.PyJWTError as e:
        print(f"JWT verification failed: {e}")
        return None

API_TOKEN = os.getenv("FOOTBALL_DATA_API_KEY")
SAFE_QUERY_PATTERN = re.compile(r"^[a-zA-Z0-9\s]{1,50}$")

# Allowlists for query parameters (stronger than regex for fixed options)
VALID_FILTERS = {"all", "upcoming", "previous"}
VALID_SORTS = {"asc", "desc"}


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "healthy"}), 200


@app.route("/api/refresh", methods=["POST"])
def refresh_data():
    """Fetches PL standings AND matches (2 API calls total) and caches them in DynamoDB."""
    if not API_TOKEN:
        return jsonify({"error": "Missing FOOTBALL_DATA_API_KEY"}), 500

    headers = {"X-Auth-Token": API_TOKEN}

    try:
        # 1. Fetch and cache Standings
        standings_res = requests.get(
            "https://api.football-data.org/v4/competitions/PL/standings",
            headers=headers,
            timeout=10,
        )
        standings_res.raise_for_status()
        standings_table = standings_res.json()["standings"][0]["table"]

        # 1a. Fetch team squads (1 extra free-tier API call)
        teams_res = requests.get(
            "https://api.football-data.org/v4/competitions/PL/teams",
            headers=headers,
            timeout=10,
        )
        teams_res.raise_for_status()
        squads_by_id = {}
        for t in teams_res.json().get("teams", []):
            # Keep id, name, and position for each player in the squad
            squads_by_id[t["id"]] = [
                {
                    "id": str(p["id"]),
                    "name": p["name"],
                    "position": p.get("position") or "Player",
                }
                for p in t.get("squad", [])
            ]

        with teams_table.batch_writer() as batch:
            for row in standings_table:
                batch.put_item(Item={
                    "teamName": row["team"]["name"],
                    "teamId": row["team"]["id"],
                    "position": row["position"],
                    "played": row["playedGames"],
                    "wins": row["won"],
                    "draws": row["draw"],
                    "losses": row["lost"],
                    "points": row["points"],
                    "squad": squads_by_id.get(row["team"]["id"], []),
                })

        # 2. Fetch and cache Matches
        matches_res = requests.get(
            "https://api.football-data.org/v4/competitions/PL/matches",
            headers=headers,
            timeout=10,
        )
        matches_res.raise_for_status()
        matches_list = matches_res.json().get("matches", [])

        with matches_table.batch_writer() as batch:
            for m in matches_list:
                batch.put_item(Item={
                    "matchId": str(m["id"]),
                    "utcDate": m["utcDate"],
                    "status": m["status"],  # FINISHED, TIMED, SCHEDULED, IN_PLAY, etc.
                    "matchday": m.get("matchday") or 0,
                    "homeTeam": m["homeTeam"]["name"],
                    "awayTeam": m["awayTeam"]["name"],
                    "homeTeamId": m["homeTeam"]["id"],
                    "awayTeamId": m["awayTeam"]["id"],
                    "homeScore": m["score"]["fullTime"]["home"],
                    "awayScore": m["score"]["fullTime"]["away"],
                })

        return jsonify({
            "message": f"Cached {len(standings_table)} teams and {len(matches_list)} matches."
        }), 200

    except requests.RequestException as e:
        print(f"External API error: {e}")
        return jsonify({"error": "Failed to fetch data from football-data.org"}), 502


@app.route("/api/standings", methods=["GET"])
def get_standings():
    query = request.args.get("q", "").strip()
    if query and not SAFE_QUERY_PATTERN.match(query):
        return jsonify({"error": "Invalid search query. Use only letters and numbers."}), 400

    try:
        teams = teams_table.scan().get("Items", [])
        if query:
            teams = [t for t in teams if query.lower() in t["teamName"].lower()]
        teams.sort(key=lambda t: int(t["position"]))
        return jsonify(teams), 200
    except Exception as e:
        print(f"DynamoDB error: {e}")
        return jsonify({"error": "Database read failed"}), 500


@app.route("/api/matches", methods=["GET"])
def get_matches():
    """Search, filter (upcoming/previous/all), and sort Premier League matches."""
    query = request.args.get("q", "").strip()
    match_filter = request.args.get("filter", "upcoming").lower()
    sort_order = request.args.get("sort", "asc").lower()

    # Input validation: regex for free text, strict allowlists for filter/sort
    if query and not SAFE_QUERY_PATTERN.match(query):
        return jsonify({"error": "Invalid search query. Use only letters and numbers."}), 400
    if match_filter not in VALID_FILTERS:
        return jsonify({"error": "Invalid filter. Use: all, upcoming, or previous."}), 400
    if sort_order not in VALID_SORTS:
        return jsonify({"error": "Invalid sort. Use: asc or desc."}), 400

    try:
        matches = matches_table.scan().get("Items", [])

        # Filter by status
        if match_filter == "upcoming":
            # football-data.org marks upcoming games as TIMED (kickoff set) or SCHEDULED
            matches = [m for m in matches if m["status"] in {"SCHEDULED", "TIMED", "IN_PLAY"}]
        elif match_filter == "previous":
            matches = [m for m in matches if m["status"] == "FINISHED"]

        # Search by either home or away team name
        if query:
            q_lower = query.lower()
            matches = [
                m for m in matches
                if q_lower in m["homeTeam"].lower() or q_lower in m["awayTeam"].lower()
            ]

        # Sort chronologically using ISO 8601 utcDate
        matches.sort(key=lambda m: m["utcDate"], reverse=(sort_order == "desc"))

        # Limit to 25 results by default so the UI stays fast and readable
        return jsonify(matches[:25]), 200

    except Exception as e:
        print(f"DynamoDB error: {e}")
        return jsonify({"error": "Database read failed"}), 500


@app.route("/api/auth/exchange", methods=["POST"])
def exchange_code():
    """Trades the single-use Cognito authorization code for an ID token."""
    body = request.get_json(silent=True) or {}
    code = body.get("code", "").strip()
    if not code:
        return jsonify({"error": "Missing authorization code"}), 400

    token_url = f"{COGNITO_DOMAIN}/oauth2/token"
    payload = {
        "grant_type": "authorization_code",
        "client_id": COGNITO_CLIENT_ID,
        "code": code,
        "redirect_uri": COGNITO_REDIRECT_URI,
    }

    # Include client_secret ONLY if your Cognito App Client was created with one
    client_secret = os.getenv("COGNITO_CLIENT_SECRET")
    if client_secret:
        payload["client_secret"] = client_secret

    try:
        res = requests.post(
            token_url,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )
        if not res.ok:
            print(f"Cognito token error: {res.text}")
            return jsonify({"error": "Failed to exchange code with Cognito"}), 401

        tokens = res.json()
        return jsonify({"id_token": tokens.get("id_token")}), 200
    except requests.RequestException as e:
        print(f"Cognito request failed: {e}")
        return jsonify({"error": "Auth service unavailable"}), 502


@app.route("/api/favorites", methods=["GET"])
def list_favorites():
    """READ: Returns all favorite teams for the logged-in user."""
    user = get_authenticated_user()
    if not user:
        return jsonify({"error": "Unauthorized. Please log in."}), 401

    try:
        res = favorites_table.query(
            KeyConditionExpression=Key("userId").eq(user["userId"])
        )
        return jsonify({"email": user["email"], "favorites": res.get("Items", [])}), 200
    except Exception as e:
        print(f"DynamoDB error: {e}")
        return jsonify({"error": "Failed to load favorites"}), 500


@app.route("/api/favorites", methods=["POST"])
def add_favorite():
    """CREATE: Stars a team for the logged-in user (idempotent upsert)."""
    user = get_authenticated_user()
    if not user:
        return jsonify({"error": "Unauthorized. Please log in."}), 401

    body = request.get_json(silent=True) or {}
    team_name = body.get("teamName", "").strip()

    if not SAFE_QUERY_PATTERN.match(team_name):
        return jsonify({"error": "Invalid team name."}), 400

    try:
        item = {"userId": user["userId"], "teamName": team_name}
        favorites_table.put_item(Item=item)
        return jsonify(item), 201
    except Exception as e:
        print(f"DynamoDB error: {e}")
        return jsonify({"error": "Failed to save favorite"}), 500


@app.route("/api/favorites/<path:team_name>", methods=["DELETE"])
def delete_favorite(team_name):
    """DELETE: Removes a team from the logged-in user's favorites."""
    user = get_authenticated_user()
    if not user:
        return jsonify({"error": "Unauthorized. Please log in."}), 401

    team_name = team_name.strip()
    if not SAFE_QUERY_PATTERN.match(team_name):
        return jsonify({"error": "Invalid team name."}), 400

    try:
        favorites_table.delete_item(
            Key={"userId": user["userId"], "teamName": team_name}
        )
        return jsonify({"message": f"Removed {team_name}"}), 200
    except Exception as e:
        print(f"DynamoDB error: {e}")
        return jsonify({"error": "Failed to delete favorite"}), 500


@app.route("/api/matches/<match_id>", methods=["GET"])
def get_match_detail(match_id):
    """Returns match score, both teams' squads, community averages, and the user's ratings."""
    if not match_id.isdigit():
        return jsonify({"error": "Invalid match ID."}), 400

    user = get_authenticated_user()  # Optional: guests can view scores/averages, logged-in users see their picks

    try:
        match = matches_table.get_item(Key={"matchId": match_id}).get("Item")
        if not match:
            return jsonify({"error": "Match not found."}), 404

        # Pull cached squads for home and away teams from PremScoresTeams
        home_team_item = teams_table.get_item(Key={"teamName": match["homeTeam"]}).get("Item") or {}
        away_team_item = teams_table.get_item(Key={"teamName": match["awayTeam"]}).get("Item") or {}

        # Fetch all ratings for this match in ONE Query
        ratings_res = ratings_table.query(
            KeyConditionExpression=Key("matchId").eq(match_id)
        )
        all_ratings = ratings_res.get("Items", [])

        # Aggregate averages per target ("MATCH" or "PLAYER#<playerId>")
        totals = {}
        counts = {}
        user_ratings = {}

        for r in all_ratings:
            target_key = "MATCH" if r["targetType"] == "MATCH" else f"PLAYER#{r['targetId']}"
            score_val = int(r["rating"])
            totals[target_key] = totals.get(target_key, 0) + score_val
            counts[target_key] = counts.get(target_key, 0) + 1

            if user and r["userId"] == user["userId"]:
                user_ratings[target_key] = score_val

        averages = {
            k: {"avg": round(totals[k] / counts[k], 1), "count": counts[k]}
            for k in totals
        }

        return jsonify({
            "match": match,
            "homeSquad": home_team_item.get("squad", []),
            "awaySquad": away_team_item.get("squad", []),
            "averages": averages,
            "userRatings": user_ratings,
        }), 200

    except Exception as e:
        print(f"Match detail error: {e}")
        return jsonify({"error": "Failed to load match details"}), 500


@app.route("/api/matches/<match_id>/rate", methods=["POST"])
def rate_match_or_player(match_id):
    """Saves or updates a 1-10 rating for a player or the overall match."""
    user = get_authenticated_user()
    if not user:
        return jsonify({"error": "Please log in to submit ratings."}), 401

    if not match_id.isdigit():
        return jsonify({"error": "Invalid match ID."}), 400

    body = request.get_json(silent=True) or {}
    target_type = str(body.get("targetType", "")).upper()
    target_id = str(body.get("targetId", "")).strip()
    rating = body.get("rating")

    # Strict server-side validation (never trust frontend buttons alone)
    if target_type not in {"PLAYER", "MATCH"}:
        return jsonify({"error": "targetType must be PLAYER or MATCH."}), 400
    if target_type == "PLAYER" and not target_id.isdigit():
        return jsonify({"error": "Invalid player ID."}), 400
    if not isinstance(rating, int) or isinstance(rating, bool) or not (1 <= rating <= 10):
        return jsonify({"error": "Rating must be a whole number between 1 and 10."}), 400

    effective_target_id = match_id if target_type == "MATCH" else target_id
    rating_key = f"{target_type}#{effective_target_id}#{user['userId']}"

    try:
        ratings_table.put_item(Item={
            "matchId": match_id,
            "ratingKey": rating_key,
            "targetType": target_type,
            "targetId": effective_target_id,
            "userId": user["userId"],
            "rating": rating,
        })
        return jsonify({"message": "Rating saved", "rating": rating}), 200
    except Exception as e:
        print(f"DynamoDB rating error: {e}")
        return jsonify({"error": "Failed to save rating"}), 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)