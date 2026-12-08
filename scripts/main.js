// ============================================================================
// 1. SHARED STATE & DOM REFERENCES
// ============================================================================
let favoriteTeams = new Set();
let allStandingsData = []; // Full 20-team cache so favorite cards keep live stats during search
let currentDisplayedStandings = []; // Currently visible standings (may be filtered by search)

const statusEl = document.getElementById("status");
const favoritesSection = document.getElementById("favoritesSection");
const favoritesList = document.getElementById("favoritesList");

const standingsList = document.getElementById("standingsList");
const searchInput = document.getElementById("mySearch");

const matchesList = document.getElementById("matchesList");
const matchSearch = document.getElementById("matchSearch");
const matchFilter = document.getElementById("matchFilter");
const matchSort = document.getElementById("matchSort");
const nextMatchTeams = document.getElementById("nextMatchTeams");
const nextMatchDate = document.getElementById("nextMatchDate");

const matchModal = document.getElementById("matchModal");
const closeModalBtn = document.getElementById("closeModalBtn");

function getAuthHeaders() {
    const token = sessionStorage.getItem("premscores_id_token");
    return token
        ? { "Content-Type": "application/json", Authorization: `Bearer ${token}` }
        : { "Content-Type": "application/json" };
}

function formatMatchDate(isoString) {
    return new Date(isoString).toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
    });
}

// ============================================================================
// 2. COGNITO AUTHENTICATION
// ============================================================================
async function initAuth() {
    const urlParams = new URLSearchParams(window.location.search);
    const authCode = urlParams.get("code");

    if (authCode) {
        try {
            const res = await fetch("/api/auth/exchange", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ code: authCode }),
            });
            const data = await res.json();
            if (res.ok && data.id_token) {
                sessionStorage.setItem("premscores_id_token", data.id_token);
            }
        } catch (err) {
            console.error("Auth exchange failed:", err);
        } finally {
            // Strip single-use ?code= from the URL so refreshing doesn't fail
            window.history.replaceState({}, document.title, window.location.pathname);
        }
    }

    if (sessionStorage.getItem("premscores_id_token")) {
        await loadFavorites();
    }
}

// ============================================================================
// 3. FAVORITES (STAR TOGGLE & HOMEPAGE CARDS)
// ============================================================================
async function loadFavorites() {
    const token = sessionStorage.getItem("premscores_id_token");
    if (!token) return;

    try {
        const res = await fetch("/api/favorites", { headers: getAuthHeaders() });
        if (res.status === 401) {
            sessionStorage.removeItem("premscores_id_token");
            if (statusEl) statusEl.textContent = "Session expired. Please log in again.";
            if (favoritesSection) favoritesSection.style.display = "none";
            return;
        }

        const data = await res.json();
        if (statusEl) statusEl.textContent = `Welcome, ${data.email}!`;
        favoriteTeams = new Set(data.favorites.map((f) => f.teamName));

        renderFavoritesHomepage();
        renderStandings(currentDisplayedStandings);
    } catch (err) {
        console.error("Failed to load favorites:", err);
    }
}

function renderFavoritesHomepage() {
    if (!favoritesSection || !favoritesList) return;

    if (favoriteTeams.size === 0) {
        favoritesSection.style.display = "none";
        return;
    }

    favoritesSection.style.display = "block";
    favoritesList.innerHTML = "";

    favoriteTeams.forEach((teamName) => {
        const stats = allStandingsData.find((t) => t.teamName === teamName);

        const card = document.createElement("div");
        card.className = "fav-card";

        const title = document.createElement("strong");
        title.textContent = teamName;

        const info = document.createElement("p");
        info.textContent = stats
            ? `#${stats.position} • ${stats.points} pts (${stats.wins}W ${stats.draws}D ${stats.losses}L)`
            : "Favorited";

        const removeBtn = document.createElement("button");
        removeBtn.textContent = "★ Unfavorite";
        removeBtn.className = "star-btn active";
        removeBtn.addEventListener("click", () => toggleFavorite(teamName));

        card.append(title, info, removeBtn);
        favoritesList.appendChild(card);
    });
}

async function toggleFavorite(teamName) {
    const token = sessionStorage.getItem("premscores_id_token");
    if (!token) {
        alert("Please log in to favorite teams.");
        return;
    }

    const isFav = favoriteTeams.has(teamName);
    try {
        const res = isFav
            ? await fetch(`/api/favorites/${encodeURIComponent(teamName)}`, {
                method: "DELETE",
                headers: getAuthHeaders(),
            })
            : await fetch("/api/favorites", {
                method: "POST",
                headers: getAuthHeaders(),
                body: JSON.stringify({ teamName }),
            });

        if (res.ok) {
            if (isFav) favoriteTeams.delete(teamName);
            else favoriteTeams.add(teamName);

            renderFavoritesHomepage();
            renderStandings(currentDisplayedStandings);
        } else {
            const err = await res.json();
            alert(err.error || "Could not update favorite.");
        }
    } catch (err) {
        console.error("Favorite toggle failed:", err);
    }
}

// ============================================================================
// 4. LEAGUE STANDINGS & SEARCH
// ============================================================================
function renderStandings(teams) {
    if (!standingsList) return;
    standingsList.innerHTML = "";

    if (!teams || teams.length === 0) {
        const li = document.createElement("li");
        li.textContent = "No matching teams found.";
        standingsList.appendChild(li);
        return;
    }

    teams.forEach((team) => {
        const li = document.createElement("li");
        li.className = "standing-row";

        const starBtn = document.createElement("button");
        const isFav = favoriteTeams.has(team.teamName);
        starBtn.textContent = isFav ? "★" : "☆";
        starBtn.className = isFav ? "star-btn active" : "star-btn";
        starBtn.title = isFav ? "Remove from favorites" : "Add to favorites";
        starBtn.addEventListener("click", () => toggleFavorite(team.teamName));

        const text = document.createElement("span");
        text.textContent = ` ${team.teamName} — ${team.points} pts (${team.wins}W ${team.draws}D ${team.losses}L)`;

        li.append(starBtn, text);
        standingsList.appendChild(li);
    });
}

async function loadStandings(query = "") {
    if (!standingsList) return;

    const url = query
        ? `/api/standings?q=${encodeURIComponent(query)}`
        : `/api/standings`;

    try {
        const res = await fetch(url);
        const data = await res.json();

        if (!res.ok) {
            standingsList.innerHTML = "";
            const li = document.createElement("li");
            li.textContent = data.error || "Invalid search.";
            standingsList.appendChild(li);
            return;
        }

        // Only overwrite the master cache when loading the full unfiltered table
        if (!query) {
            allStandingsData = data;
            renderFavoritesHomepage();
        }

        currentDisplayedStandings = data;
        renderStandings(data);
    } catch (err) {
        console.error("Failed to load standings:", err);
        standingsList.innerHTML = "<li>Unable to load standings right now.</li>";
    }
}

// ============================================================================
// 5. PREMIER LEAGUE MATCHES (SEARCH, FILTER, SORT)
// ============================================================================
async function loadMatches() {
    if (!matchesList) return;

    const q = matchSearch ? matchSearch.value.trim() : "";
    const filter = matchFilter ? matchFilter.value : "upcoming";
    const sort = matchSort ? matchSort.value : "asc";

    const params = new URLSearchParams({ filter, sort });
    if (q) params.append("q", q);

    try {
        const res = await fetch(`/api/matches?${params.toString()}`);
        const data = await res.json();

        matchesList.innerHTML = "";

        if (!res.ok) {
            const li = document.createElement("li");
            li.textContent = data.error || "Invalid match query.";
            matchesList.appendChild(li);
            return;
        }

        if (data.length === 0) {
            const li = document.createElement("li");
            li.textContent = "No matches found.";
            matchesList.appendChild(li);
            return;
        }

        // Populate the homepage "Next Upcoming Game" card on initial upcoming load
        if (filter === "upcoming" && sort === "asc" && !q && nextMatchTeams) {
            const next = data[0];
            nextMatchTeams.textContent = `${next.homeTeam} vs ${next.awayTeam}`;
            if (nextMatchDate) nextMatchDate.textContent = formatMatchDate(next.utcDate);
        }

        data.forEach((m) => {
            const li = document.createElement("li");
            li.className = "match-item";
            const score = m.status === "FINISHED" ? ` (${m.homeScore} - ${m.awayScore})` : "";
            li.textContent = `${formatMatchDate(m.utcDate)} — ${m.homeTeam} vs ${m.awayTeam}${score}`;
            li.addEventListener("click", () => openMatchModal(m.matchId));
            matchesList.appendChild(li);
        });
    } catch (err) {
        console.error("Failed to load matches:", err);
        matchesList.innerHTML = "<li>Unable to load matches right now.</li>";
    }
}

// ============================================================================
// 6. MATCH DETAIL MODAL & 1-10 RATING BUTTONS
// ============================================================================
if (closeModalBtn && matchModal) {
    closeModalBtn.addEventListener("click", () => {
        matchModal.style.display = "none";
    });

    // Also close the modal when clicking the dark backdrop outside the card
    matchModal.addEventListener("click", (e) => {
        if (e.target === matchModal) {
            matchModal.style.display = "none";
        }
    });
}

function buildRatingButtons(matchId, targetType, targetId, selectedRating, onRated) {
    const container = document.createElement("div");
    container.className = "rating-buttons";

    for (let i = 1; i <= 10; i++) {
        const btn = document.createElement("button");
        btn.textContent = i;
        btn.className = selectedRating === i ? "rate-btn selected" : "rate-btn";

        btn.addEventListener("click", async () => {
            if (!sessionStorage.getItem("premscores_id_token")) {
                alert("Please log in to rate players and matches.");
                return;
            }
            const res = await fetch(`/api/matches/${matchId}/rate`, {
                method: "POST",
                headers: getAuthHeaders(),
                body: JSON.stringify({ targetType, targetId, rating: i }),
            });
            if (res.ok) {
                onRated();
            } else {
                const err = await res.json();
                alert(err.error || "Could not save rating.");
            }
        });

        container.appendChild(btn);
    }
    return container;
}

async function openMatchModal(matchId) {
    if (!matchModal) return;

    matchModal.style.display = "flex";
    document.getElementById("modalTitle").textContent = "Loading match...";
    document.getElementById("modalScore").textContent = "";
    document.getElementById("modalMeta").textContent = "";

    try {
        const res = await fetch(`/api/matches/${matchId}`, { headers: getAuthHeaders() });
        if (!res.ok) {
            document.getElementById("modalTitle").textContent = "Unable to load match details.";
            return;
        }

        const { match, homeSquad, awaySquad, averages, userRatings } = await res.json();

        document.getElementById("modalTitle").textContent = `${match.homeTeam} vs ${match.awayTeam}`;
        const scoreText =
            match.homeScore !== null && match.homeScore !== undefined
                ? `${match.homeScore} - ${match.awayScore}`
                : "Upcoming (No score yet)";
        document.getElementById("modalScore").textContent = scoreText;
        document.getElementById("modalMeta").textContent = `${formatMatchDate(match.utcDate)} • ${match.status}`;

        function renderSquad(containerId, titleId, teamName, squad) {
            document.getElementById(titleId).textContent = teamName;
            const box = document.getElementById(containerId);
            box.innerHTML = "";

            if (!squad || squad.length === 0) {
                box.textContent = "No squad data cached yet. Run /api/refresh.";
                return;
            }

            squad.forEach((player) => {
                const row = document.createElement("div");
                row.className = "player-rating-row";

                const key = `PLAYER#${player.id}`;
                const avgInfo = averages[key]
                    ? `Avg: ${averages[key].avg}/10 (${averages[key].count})`
                    : "No ratings yet";

                const label = document.createElement("div");
                label.textContent = `${player.name} (${player.position}) — ${avgInfo}`;

                const btns = buildRatingButtons(matchId, "PLAYER", player.id, userRatings[key], () =>
                    openMatchModal(matchId)
                );

                row.append(label, btns);
                box.appendChild(row);
            });
        }

        renderSquad("homeSquadList", "homeSquadTitle", match.homeTeam, homeSquad);
        renderSquad("awaySquadList", "awaySquadTitle", match.awayTeam, awaySquad);

        const matchAvg = averages["MATCH"]
            ? `Community Match Rating: ${averages["MATCH"].avg}/10 (${averages["MATCH"].count} votes)`
            : "Be the first to rate this match!";
        document.getElementById("overallMatchAvg").textContent = matchAvg;

        const overallBox = document.getElementById("overallMatchButtons");
        overallBox.innerHTML = "";
        overallBox.appendChild(
            buildRatingButtons(matchId, "MATCH", matchId, userRatings["MATCH"], () =>
                openMatchModal(matchId)
            )
        );
    } catch (err) {
        console.error("Failed to open match modal:", err);
        document.getElementById("modalTitle").textContent = "Error loading match details.";
    }
}

// ============================================================================
// 7. EVENT LISTENERS & INITIAL PAGE LOAD
// ============================================================================
if (searchInput) {
    let searchTimeout;
    searchInput.addEventListener("input", (e) => {
        clearTimeout(searchTimeout);
        const query = e.target.value.trim();
        searchTimeout = setTimeout(() => loadStandings(query), 250);
    });
}

if (matchSearch && matchFilter && matchSort) {
    let matchTimeout;
    matchSearch.addEventListener("input", () => {
        clearTimeout(matchTimeout);
        matchTimeout = setTimeout(loadMatches, 250);
    });
    matchFilter.addEventListener("change", loadMatches);
    matchSort.addEventListener("change", loadMatches);
}

// Kick off initial data loads in parallel
initAuth();
loadStandings();
loadMatches();