from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests
import streamlit as st

# --- 1. PAGE CONFIGURATION ---
st.set_page_config(
    page_title="FPL Dynamic Signal Scanner", page_icon="⚽", layout="wide"
)

st.title("⚽ FPL Custom Signal & Threshold Scanner")
st.markdown(
    "Filter live Fantasy Premier League data dynamically or backtest any completed gameweek without lookahead bias."
)


# --- 2. LOAD LIVE FPL & FIXTURE DATA ---
@st.cache_data(ttl=3600)
def load_fpl_data():
    url_bootstrap = "https://fantasy.premierleague.com/api/bootstrap-static/"
    url_fixtures = "https://fantasy.premierleague.com/api/fixtures/"

    try:
        response_b = requests.get(url_bootstrap, timeout=15)
        response_f = requests.get(url_fixtures, timeout=15)
    except Exception:
        return None, None, None, None

    if response_b.status_code != 200 or response_f.status_code != 200:
        return None, None, None, None

    data = response_b.json()
    fixtures = response_f.json()

    players = pd.DataFrame(data["elements"])
    teams_df = pd.DataFrame(data["teams"])
    element_types = pd.DataFrame(data["element_types"])

    team_mapping = teams_df.set_index("id")["short_name"].to_dict()
    players["team_name"] = players["team"].map(team_mapping)

    position_mapping = element_types.set_index("id")["singular_name"].to_dict()
    players["position"] = players["element_type"].map(position_mapping)

    players["now_cost"] = players["now_cost"] / 10.0

    return players, fixtures, teams_df, data


with st.spinner("Connecting to live FPL data & fixture feed..."):
    df_players, fixtures, teams_df, raw_data = load_fpl_data()

if df_players is None:
    st.error("Failed to fetch live data from Fantasy Premier League API. Please try again later.")
    st.stop()


def build_defensive_metric(df):
    col = "clearances_blocks_interceptions"
    if col not in df.columns:
        df[col] = 0
    df["defensive_contributions"] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    return df


df_players = build_defensive_metric(df_players)


def _fetch_single_player_history_full(pid):
    try:
        r = requests.get(
            f"https://fantasy.premierleague.com/api/element-summary/{pid}/",
            timeout=10,
        )
        if r.status_code != 200:
            return pid, []
        history = r.json().get("history", [])
        return pid, history if isinstance(history, list) else []
    except Exception:
        return pid, []


@st.cache_data(ttl=3600)
def fetch_all_player_histories(player_ids, max_workers=12):
    """Fetch full match histories once per session so GW switching & backtests are fast."""
    histories = {}
    if not player_ids:
        return histories

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_fetch_single_player_history_full, pid) for pid in player_ids]
        for fut in as_completed(futures):
            pid, hist = fut.result()
            histories[int(pid)] = hist
    return histories


def _summarize_matches(pid, matches):
    sum_mins = sum(int(g.get("minutes", 0) or 0) for g in matches)
    sum_goals = sum(int(g.get("goals_scored", 0) or 0) for g in matches)
    sum_assists = sum(int(g.get("assists", 0) or 0) for g in matches)
    sum_gi = sum_goals + sum_assists
    sum_xg = sum(float(g.get("expected_goals", 0) or 0) for g in matches)
    sum_xa = sum(float(g.get("expected_assists", 0) or 0) for g in matches)
    sum_inf = sum(float(g.get("influence", 0) or 0) for g in matches)
    sum_creat = sum(float(g.get("creativity", 0) or 0) for g in matches)
    sum_threat = sum(float(g.get("threat", 0) or 0) for g in matches)
    sum_pts = sum(int(g.get("total_points", 0) or 0) for g in matches)
    sum_bps = sum(int(g.get("bps", 0) or 0) for g in matches)
    sum_bonus = sum(int(g.get("bonus", 0) or 0) for g in matches)
    sum_cs = sum(int(g.get("clean_sheets", 0) or 0) for g in matches)

    sum_def = 0
    for g in matches:
        for def_key in ["defensive_contributions", "clearances_blocks_interceptions"]:
            if def_key in g:
                sum_def += int(g.get(def_key, 0) or 0)
                break

    gw_groups = {}
    for match in matches:
        gw = match.get("round")
        if gw is not None:
            gw_groups.setdefault(int(gw), []).append(match)
    sorted_gws = sorted(gw_groups.keys())

    form_trend_val = 0.0
    form_status = "Stable ➡️"

    if len(sorted_gws) >= 4:
        last_two_matches = [m for gw in sorted_gws[-2:] for m in gw_groups[gw]]
        baseline_matches = [m for gw in sorted_gws[:-2] for m in gw_groups[gw]]

        def get_composite_score(ms):
            n = len(ms)
            if n == 0:
                return 0.0
            xgi = sum(
                float(g.get("expected_goals", 0) or 0) + float(g.get("expected_assists", 0) or 0)
                for g in ms
            ) / n
            threat = (sum(float(g.get("threat", 0) or 0) for g in ms) / n) / 100.0
            influence = (sum(float(g.get("influence", 0) or 0) for g in ms) / n) / 100.0
            return (influence * 0.40) + (xgi * 0.30) + (threat * 0.30)

        form_trend_val = round(get_composite_score(last_two_matches) - get_composite_score(baseline_matches), 2)
        if form_trend_val > 0.10:
            form_status = "Surging 📈"
        elif form_trend_val < -0.10:
            form_status = "Cooling 📉"

    return {
        "id": pid,
        "minutes": sum_mins,
        "total_points": sum_pts,
        "goals_scored": sum_goals,
        "assists": sum_assists,
        "goal_involvements": sum_gi,
        "expected_goals": sum_xg
