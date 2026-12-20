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
        "expected_goals": sum_xg,
        "expected_assists": sum_xa,
        "expected_goal_involvements": sum_xg + sum_xa,
        "influence": sum_inf,
        "creativity": sum_creat,
        "threat": sum_threat,
        "bps": sum_bps,
        "bonus": sum_bonus,
        "clean_sheets": sum_cs,
        "defensive_contributions": sum_def,
        "form_trend_delta": form_trend_val,
        "form_status": form_status,
        "matches_count": len(matches),
    }


def build_window_and_actuals_df(histories_map, player_ids, num_gameweeks, max_round=None, target_gw=None):
    """
    - If max_round is set (backtest GW K): only uses matches with round <= max_round for features.
    - If target_gw is set: also returns realized actuals for target_gw and target_gw..target_gw+2.
    """
    rows = []
    for pid in player_ids:
        hist = histories_map.get(int(pid), [])
        if not hist:
            continue

        eligible = [
            m for m in hist
            if m.get("round") is not None and (max_round is None or int(m["round"]) <= int(max_round))
        ]

        gw_groups = {}
        for match in eligible:
            gw = int(match["round"])
            gw_groups.setdefault(gw, []).append(match)

        sorted_gws = sorted(gw_groups.keys())
        window_gws = sorted_gws[-num_gameweeks:] if num_gameweeks > 0 else []
        window_matches = [m for gw in window_gws for m in gw_groups[gw]]

        rec = _summarize_matches(pid, window_matches) if window_matches else {
            "id": pid,
            "minutes": 0, "total_points": 0, "goals_scored": 0, "assists": 0,
            "goal_involvements": 0, "expected_goals": 0.0, "expected_assists": 0.0,
            "expected_goal_involvements": 0.0, "influence": 0.0, "creativity": 0.0,
            "threat": 0.0, "bps": 0, "bonus": 0, "clean_sheets": 0,
            "defensive_contributions": 0, "form_trend_delta": 0.0,
            "form_status": "Stable ➡️", "matches_count": 0,
        }

        if target_gw is not None:
            gw_matches = [m for m in hist if m.get("round") is not None and int(m["round"]) == int(target_gw)]
            gw3_matches = [
                m for m in hist
                if m.get("round") is not None and int(target_gw) <= int(m["round"]) <= int(target_gw) + 2
            ]
            rec["actual_gw_points"] = sum(int(m.get("total_points", 0) or 0) for m in gw_matches)
            rec["actual_gw_minutes"] = sum(int(m.get("minutes", 0) or 0) for m in gw_matches)
            rec["actual_gw_gi"] = sum(
                int(m.get("goals_scored", 0) or 0) + int(m.get("assists", 0) or 0) for m in gw_matches
            )
            rec["actual_gw_matches"] = len(gw_matches)
            rec["actual_3gw_points"] = sum(int(m.get("total_points", 0) or 0) for m in gw3_matches)
            rec["actual_3gw_matches"] = len(gw3_matches)

        rows.append(rec)

    return pd.DataFrame(rows) if rows else pd.DataFrame()


def get_past_fixtures(fixtures_list, cutoff_event=None):
    if cutoff_event is None:
        return [f for f in fixtures_list if f.get("finished")]
    return [
        f for f in fixtures_list
        if f.get("finished") and f.get("event") is not None and int(f["event"]) <= int(cutoff_event)
    ]


def get_future_fixtures(fixtures_list, start_event=None):
    if start_event is None:
        return sorted(
            [f for f in fixtures_list if not f.get("finished")],
            key=lambda x: x.get("event") if x.get("event") is not None else 999,
        )
    return sorted(
        [f for f in fixtures_list if f.get("event") is not None and int(f["event"]) >= int(start_event)],
        key=lambda x: int(x.get("event", 999)),
    )


def calculate_recent_opponent_stats(opponent_id, past_fixtures, window=5):
    if not opponent_id or pd.isna(opponent_id) or not past_fixtures:
        return 1.0, 0.0, 0.0

    opponent_id = int(opponent_id)
    opp_fixtures = [
        f for f in past_fixtures
        if f.get("team_h") == opponent_id or f.get("team_a") == opponent_id
    ]
    if not opp_fixtures:
        return 1.0, 0.0, 0.0

    opp_fixtures = sorted(opp_fixtures, key=lambda x: x.get("event", 0), reverse=True)[:window]
    total_conceded = 0
    total_scored = 0
    for match in opp_fixtures:
        if match["team_h"] == opponent_id:
            total_conceded += match.get("team_a_score", 0) or 0
            total_scored += match.get("team_h_score", 0) or 0
        else:
            total_conceded += match.get("team_h_score", 0) or 0
            total_scored += match.get("team_a_score", 0) or 0

    conceded_per_match = total_conceded / len(opp_fixtures)
    scored_per_match = total_scored / len(opp_fixtures)
    return round(conceded_per_match / 1.3, 2), round(scored_per_match, 2), round(conceded_per_match, 2)


def calculate_next_3_opponents_stats(team_id, future_fixtures, past_fixtures, teams_df, window=3):
    if not team_id or pd.isna(team_id) or not future_fixtures:
        return 0.0, 0.0, "None"

    team_id = int(team_id)
    next_3 = [
        f for f in future_fixtures if f.get("team_h") == team_id or f.get("team_a") == team_id
    ][:3]
    if not next_3:
        return 0.0, 0.0, "No fixtures"

    team_short_map = teams_df.set_index("id")["short_name"].to_dict()
    opp_details = []
    total_opp_scored = 0.0
    total_opp_conceded = 0.0
    count = 0

    for f in next_3:
        opp_id = f["team_a"] if f["team_h"] == team_id else f["team_h"]
        opp_details.append(team_short_map.get(opp_id, "Unknown"))

        opp_past = sorted(
            [fix for fix in past_fixtures if fix.get("team_h") == opp_id or fix.get("team_a") == opp_id],
            key=lambda x: x.get("event", 0),
            reverse=True,
        )[:window]
        if opp_past:
            scored_sum = sum(
                (fix.get("team_h_score", 0) if fix["team_h"] == opp_id else fix.get("team_a_score", 0)) or 0
                for fix in opp_past
            )
            conceded_sum = sum(
                (fix.get("team_a_score", 0) if fix["team_h"] == opp_id else fix.get("team_h_score", 0)) or 0
                for fix in opp_past
            )
            total_opp_scored += scored_sum / len(opp_past)
            total_opp_conceded += conceded_sum / len(opp_past)
            count += 1

    avg_scored = round(total_opp_scored / count, 2) if count > 0 else 0.0
    avg_conceded = round(total_opp_conceded / count, 2) if count > 0 else 0.0
    return avg_scored, avg_conceded, ", ".join(opp_details)


def build_team_form_multiplier(past_fixtures, teams_df, window=5):
    multipliers = {}
    if not past_fixtures or teams_df is None or teams_df.empty:
        return multipliers

    for team_id in teams_df["id"]:
        tid = int(team_id)
        finished = sorted(
            [f for f in past_fixtures if f.get("team_h") == tid or f.get("team_a") == tid],
            key=lambda x: x.get("event", 0),
            reverse=True,
        )[:window]
        if not finished:
            multipliers[tid] = 1.0
            continue

        gd_sum = 0.0
        for match in finished:
            h_goals = float(match.get("team_h_score", 0) or 0)
            a_goals = float(match.get("team_a_score", 0) or 0)
            gd_sum += (h_goals - a_goals) if match.get("team_h") == tid else (a_goals - h_goals)

        mult = 1.0 + ((gd_sum / len(finished)) * 0.04)
        multipliers[tid] = round(max(0.92, min(1.08, mult)), 3)
    return multipliers


def build_team_att_def_form(past_fixtures, teams_df, window=5):
    att_map, def_map, summary_map = {}, {}, {}
    if not past_fixtures or teams_df is None or teams_df.empty:
        return att_map, def_map, summary_map

    for team_id in teams_df["id"]:
        tid = int(team_id)
        finished = sorted(
            [f for f in past_fixtures if f.get("team_h") == tid or f.get("team_a") == tid],
            key=lambda x: x.get("event", 0),
            reverse=True,
        )[:window]
        if not finished:
            att_map[tid] = 1.3
            def_map[tid] = 1.3
            summary_map[tid] = "N/A"
            continue

        gf_sum = ga_sum = 0.0
        for m in finished:
            h_g = float(m.get("team_h_score", 0) or 0)
            a_g = float(m.get("team_a_score", 0) or 0)
            if m.get("team_h") == tid:
                gf_sum += h_g
                ga_sum += a_g
            else:
                gf_sum += a_g
                ga_sum += h_g

        avg_gf = round(gf_sum / len(finished), 2)
        avg_ga = round(ga_sum / len(finished), 2)
        att_map[tid] = avg_gf
        def_map[tid] = avg_ga
        summary_map[tid] = f"GF {avg_gf:.2f} | GA {avg_ga:.2f}"
    return att_map, def_map, summary_map


def check_favorable_fixture_stack(
    team_id,
    future_fixtures,
    teams_df,
    target_team_names=("Ipswich", "IPS", "Hull", "HUL", "Coventry", "COV", "Crystal Palace", "CRY", "Fulham", "Ful", "Sunderland", "SUN", "Man Utd", "MUN"),
    horizon=4,
    threshold=2,
):
    if not team_id or pd.isna(team_id) or not future_fixtures:
        return False, 0, ""

    team_id = int(team_id)
    next_fixtures = [
        f for f in future_fixtures if f.get("team_h") == team_id or f.get("team_a") == team_id
    ][:horizon]
    if not next_fixtures:
        return False, 0, ""

    team_short_map = teams_df.set_index("id")["short_name"].to_dict()
    matched_opponents = []
    for f in next_fixtures:
        opp_id = f["team_a"] if f["team_h"] == team_id else f["team_h"]
        opp_name = team_short_map.get(opp_id, "")
        if any(t.lower() in opp_name.lower() for t in target_team_names):
            matched_opponents.append(opp_name)

    count = len(matched_opponents)
    return count >= threshold, count, ", ".join(matched_opponents) if matched_opponents else "None"


# --- 3. SIDEBAR CONTROL PANEL ---
st.sidebar.header("⏱️ Mode & Backtest")
app_mode = st.sidebar.radio("App Mode", options=["Live Scanner", "Backtest Completed GW"])

completed_gws = sorted({
    int(f["event"]) for f in fixtures
    if f.get("finished") and f.get("event") is not None
})
max_completed_gw = max(completed_gws) if completed_gws else 1

backtest_gw = None
if app_mode == "Backtest Completed GW":
    if not completed_gws:
        st.sidebar.warning("No completed gameweeks found in fixtures feed.")
        backtest_gw = 1
    else:
        backtest_gw = st.sidebar.selectbox(
            "Choose Completed Gameweek",
            options=completed_gws,
            index=len(completed_gws) - 1,
        )
    if backtest_gw == 1:
        st.sidebar.info("GW 1 has no prior rounds (`<= 0`), so form/GF/GA/vulnerability default to baselines.")
    past_fixtures = get_past_fixtures(fixtures, cutoff_event=backtest_gw - 1)
    future_fixtures = get_future_fixtures(fixtures, start_event=backtest_gw)
else:
    past_fixtures = get_past_fixtures(fixtures, cutoff_event=None)
    future_fixtures = get_future_fixtures(fixtures, start_event=None)

st.sidebar.header("🔍 Filter Parameters")

forecast_horizon_mode = st.sidebar.radio(
    "Prediction Horizon",
    options=["Next 1 GW", "Next 3 GWs (Total)"],
    index=0,
)
active_pred_col = "predicted_3gw_points" if forecast_horizon_mode == "Next 3 GWs (Total)" else "predicted_gw_points"

scope_options = ["Season Totals", "Last X Gameweeks"]
data_scope = st.sidebar.radio("Data Scope", options=scope_options)

rolling_window_size = 5
if data_scope == "Last X Gameweeks":
    rolling_window_size = st.sidebar.slider("Gameweek Window Size", 1, 10, 3, 1)
    target_sample_mins = max(90.0, rolling_window_size * 90.0)
else:
    target_sample_mins = 90.0 if (app_mode == "Backtest Completed GW" and backtest_gw == 1) else 450.0

no_goals_or_assists = st.sidebar.checkbox("💎 No Goals or Assists (0 G + 0 A)", value=False)
positions = ["All"] + list(df_players["position"].unique())
selected_position = st.sidebar.selectbox("Position", positions)

min_p, max_p = float(df_players["now_cost"].min()), float(df_players["now_cost"].max())
max_price = st.sidebar.slider("Max Price (£m)", min_p, max_p, max_p, 0.1)

st.sidebar.markdown("---")
fixture_horizon = st.sidebar.slider("Fixture Horizon (Next X Games)", 1, 10, 5, 1)

team_fdr_map, next_fdr_map, next_home_map, next_opponent_map = {}, {}, {}, {}
team_short_name_map = teams_df.set_index("id")["short_name"].to_dict()

for team_id in teams_df["id"]:
    team_fixtures = [
        f for f in future_fixtures if f.get("team_h") == team_id or f.get("team_a") == team_id
    ][:fixture_horizon]

    if team_fixtures:
        difficulties = [
            f["team_h_difficulty"] if f["team_h"] == team_id else f["team_a_difficulty"]
            for f in team_fixtures
        ]
        team_fdr_map[team_id] = round(sum(difficulties) / len(difficulties), 2)
        first_fixture = team_fixtures[0]
        is_home = first_fixture["team_h"] == team_id
        next_home_map[team_id] = is_home
        next_fdr_map[team_id] = first_fixture["team_h_difficulty"] if is_home else first_fixture["team_a_difficulty"]
        next_opponent_map[team_id] = first_fixture["team_a"] if is_home else first_fixture["team_h"]
    else:
        team_fdr_map[team_id] = 3.0
        next_fdr_map[team_id] = 3.0
        next_home_map[team_id] = True
        next_opponent_map[team_id] = None

df_players["dynamic_fdr"] = df_players["team"].map(team_fdr_map)
df_players["next_fixture_fdr"] = df_players["team"].map(next_fdr_map)
df_players["next_fixture_is_home"] = df_players["team"].map(next_home_map)
df_players["upcoming_opponent_team_id"] = df_players["team"].map(next_opponent_map)
df_players["upcoming_opponent_name"] = df_players["upcoming_opponent_team_id"].map(team_short_name_map)

team_form_multiplier_map = build_team_form_multiplier(past_fixtures, teams_df, window=5)
df_players["own_team_form_mult"] = df_players["team"].map(team_form_multiplier_map).fillna(1.0)

st.sidebar.markdown("---")
st.sidebar.subheader("📊 Own Team Recent Form Filter")
team_form_gws = st.sidebar.number_input("Team Form Gameweeks (Last N)", 1, 15, 5, 1)
min_own_team_gf = st.sidebar.number_input("Min Own Team Avg Goals Scored (≥)", 0.0, 5.0, 0.0, 0.1, format="%.1f")
max_own_team_ga = st.sidebar.number_input("Max Own Team Avg Goals Conceded (≤)", 0.0, 5.0, 5.0, 0.1, format="%.1f")

team_gf_map, team_ga_map, team_att_def_str_map = build_team_att_def_form(
    past_fixtures, teams_df, window=int(team_form_gws)
)
df_players["own_team_avg_gf"] = df_players["team"].map(team_gf_map).fillna(1.3)
df_players["own_team_avg_ga"] = df_players["team"].map(team_ga_map).fillna(1.3)
df_players["own_team_att_def_str"] = df_players["team"].map(team_att_def_str_map).fillna("N/A")

team_strength_map = {
    int(t_row["id"]): {
        "attack_home": float(t_row.get("strength_attack_home", 1100) or 1100),
        "attack_away": float(t_row.get("strength_attack_away", 1100) or 1100),
        "defence_home": float(t_row.get("strength_defence_home", 1100) or 1100),
        "defence_away": float(t_row.get("strength_defence_away", 1100) or 1100),
    }
    for _, t_row in teams_df.iterrows()
}

opp_stats_list = df_players.apply(
    lambda row: calculate_recent_opponent_stats(
        row.get("upcoming_opponent_team_id"), past_fixtures, rolling_window_size
    ),
    axis=1,
)
df_players["opponent_vulnerability"] = [x[0] for x in opp_stats_list]
df_players["opp_goals_scored_per_match"] = [x[1] for x in opp_stats_list]
df_players["opp_goals_conceded_per_match"] = [x[2] for x in opp_stats_list]

next_3_stats = df_players.apply(
    lambda row: calculate_next_3_opponents_stats(row.get("team"), future_fixtures, past_fixtures, teams_df),
    axis=1,
)
df_players["next_3_opps"] = [x[2] for x in next_3_stats]
df_players["next_3_opp_goals_scored_avg"] = [x[0] for x in next_3_stats]
df_players["next_3_opp_goals_conceded_avg"] = [x[1] for x in next_3_stats]

target_teams_list = ["Ipswich", "IPS", "Hull", "HUL", "Coventry", "COV", "Crystal Palace", "CRY", "Fulham", "Ful", "Sunderland", "SUN", "Man Utd", "MUN"]
stack_stats = df_players.apply(
    lambda row: check_favorable_fixture_stack(row.get("team"), future_fixtures, teams_df, target_team_names=target_teams_list),
    axis=1,
)
df_players["has_fixture_stack"] = [x[0] for x in stack_stats]
df_players["stack_count"] = [x[1] for x in stack_stats]
df_players["stack_opponents"] = [x[2] for x in stack_stats]
df_players["Favorable Run Flag"] = df_players.apply(
    lambda r: f"🟢 {r['stack_count']} Target Games ({r['stack_opponents']})" if r["has_fixture_stack"] else "Standard",
    axis=1,
)

st.sidebar.markdown("---")
favorable_stack_only = st.sidebar.checkbox("Target 2+ vs Ipswich/Hull/Coventry/Palace/Fulham in Next 4", value=False)
max_fdr = st.sidebar.slider(f"Max Next {fixture_horizon} Fixture Difficulty (FDR)", 1.0, 5.0, 5.0, 0.1)
leaky_defenses_only = st.sidebar.checkbox("🎯 Target Leaky Defenses Only (Vulnerability > 1.2)", value=False)
blunt_attacks_only = st.sidebar.checkbox("🛡️ Target Blunt Opponent Attacks Only (Opp. Goals Scored < 1.0)", value=False)
min_minutes = st.sidebar.number_input("Min Minutes Played", 0, value=0, step=90)

metric_mode = st.sidebar.radio("Filter Threshold Mode", options=["Total Accumulation", "Per 90 Rates"])
st.sidebar.markdown("---")
if metric_mode == "Total Accumulation":
    min_influence = st.sidebar.number_input("Min Influence", 0.0, value=0.0, step=10.0)
    min_threat = st.sidebar.number_input("Min Threat", 0.0, value=0.0, step=10.0)
    min_creativity = st.sidebar.number_input("Min Creativity", 0.0, value=0.0, step=10.0)
    min_xgi = st.sidebar.number_input("Min Expected Goal Involvements (xGI)", 0.0, value=0.0, step=0.05)
    min_def_contrib = st.sidebar.number_input("Min Defensive Contributions", 0, value=0, step=5)
    min_form = st.sidebar.number_input("Min Form", 0.0, value=0.0, step=0.5)
    min_bonus = st.sidebar.number_input("Min Bonus Points", 0, value=0)
    min_bps = st.sidebar.number_input("Min Total BPS", 0, value=0)
else:
    min_influence = st.sidebar.number_input("Min Influence Per 90", 0.0, value=0.0, step=5.0)
    min_threat = st.sidebar.number_input("Min Threat Per 90", 0.0, value=0.0, step=5.0)
    min_creativity = st.sidebar.number_input("Min Creativity Per 90", 0.0, value=0.0, step=5.0)
    min_xgi = st.sidebar.number_input("Min xGI Per 90", 0.0, value=0.0, step=0.05)
    min_def_contrib = st.sidebar.number_input("Min Def Contrib Per 90", 0.0, value=0.0, step=1.0)
    min_form = st.sidebar.number_input("Min Form", 0.0, value=0.0, step=0.5)
    min_bonus = st.sidebar.number_input("Min Bonus Per 90", 0.0, value=0.0, step=0.1)
    min_bps = st.sidebar.number_input("Min BPS Per 90", 0.0, value=0.0, step=5.0)

numeric_cols = [
    "now_cost", "total_points", "goals_scored", "assists", "influence", "threat", "creativity",
    "selected_by_percent", "form", "expected_goals", "expected_assists",
    "expected_goal_involvements", "minutes", "dynamic_fdr", "next_fixture_fdr",
    "bps", "bonus", "clean_sheets", "defensive_contributions", "opponent_vulnerability",
    "opp_goals_scored_per_match", "opp_goals_conceded_per_match",
    "next_3_opp_goals_scored_avg", "next_3_opp_goals_conceded_avg",
    "own_team_avg_gf", "own_team_avg_ga",
]
for col in numeric_cols:
    if col in df_players.columns:
        df_players[col] = pd.to_numeric(df_players[col], errors="coerce").fillna(0)

df_players["goal_involvements"] = df_players.get("goals_scored", 0) + df_players.get("assists", 0)
df_players["form_status"] = "Stable ➡️"
df_players["form_trend_delta"] = 0.0

# Fetch cached histories once for players with any minutes
ids_to_fetch = df_players[df_players["minutes"] > 0]["id"].tolist()
with st.spinner("Loading cached player match histories..."):
    histories_map = fetch_all_player_histories(ids_to_fetch)

if app_mode == "Backtest Completed GW" or data_scope == "Last X Gameweeks":
    max_round = (backtest_gw - 1) if app_mode == "Backtest Completed GW" else None
    target_gw = backtest_gw if app_mode == "Backtest Completed GW" else None
    eff_window = rolling_window_size if data_scope == "Last X Gameweeks" else 999

    summary_df = build_window_and_actuals_df(
        histories_map=histories_map,
        player_ids=ids_to_fetch,
        num_gameweeks=eff_window,
        max_round=max_round,
        target_gw=target_gw,
    )
    if not summary_df.empty:
        df_players = df_players.merge(summary_df, on="id", how="left", suffixes=("", "_hist"))
        for col in [
            "minutes", "total_points", "goals_scored", "assists", "goal_involvements",
            "expected_goals", "expected_assists", "expected_goal_involvements",
            "influence", "creativity", "threat", "bps", "bonus", "clean_sheets",
            "defensive_contributions", "form_trend_delta", "form_status",
        ]:
            hist_col = col + "_hist"
            if hist_col in df_players.columns:
                df_players[col] = df_players[hist_col].fillna(0 if col != "form_status" else "Stable ➡️")
                df_players.drop(columns=[hist_col], inplace=True)

        if app_mode == "Backtest Completed GW":
            # In backtest mode, compute form from the pre-GW window rather than live form
            denom = float(max(1, min(eff_window, max(1, (backtest_gw or 1) - 1))))
            df_players["form"] = (df_players["total_points"] / denom).round(2)

for c in ["minutes", "total_points", "goals_scored", "assists", "goal_involvements", "expected_goal_involvements", "bps", "bonus", "clean_sheets", "influence", "threat", "creativity"]:
    df_players[c] = pd.to_numeric(df_players[c], errors="coerce").fillna(0)


def calc_per_90(row, col_name):
    return round((row[col_name] / row["minutes"]) * 90, 2) if row["minutes"] > 0 else 0.0


for metric, col in [
    ("points_per_90", "total_points"),
    ("bps_per_90", "bps"),
    ("bonus_per_90", "bonus"),
    ("influence_per_90", "influence"),
    ("threat_per_90", "threat"),
    ("creativity_per_90", "creativity"),
    ("xgi_per_90", "expected_goal_involvements"),
    ("def_contrib_per_90", "defensive_contributions"),
]:
    df_players[metric] = df_players.apply(lambda r: calc_per_90(r, col), axis=1)


# --- PREDICTIVE MODEL CALCULATION ---
def score_single_fixture(row, opp_id, is_home, fdr_val, opp_scored_rate, opp_conceded_rate, own_team_mult):
    minutes = float(row.get("minutes", 0) or 0)
    minutes_ratio = min(minutes / target_sample_mins, 1.0)

    if minutes_ratio < 0.4:
        confidence = minutes_ratio * 0.5
    elif minutes_ratio < 0.6:
        confidence = minutes_ratio * 0.8
    else:
        confidence = minutes_ratio

    pos = str(row.get("position", "")).upper()
    xgi_p90 = float(row.get("xgi_per_90", 0) or 0)
    threat_p90 = float(row.get("threat_per_90", 0) or 0) / 100.0
    influence_p90 = float(row.get("influence_per_90", 0) or 0)
    bps_p90 = float(row.get("bps_per_90", 0) or 0)

    if pos in ["FWD", "MID", "FORWARD", "MIDFIELDER"]:
        attacking_pts = min((xgi_p90 * 2.9) + (threat_p90 * 1.3), 6.2)
    elif pos in ["DEF", "DEFENDER"]:
        attacking_pts = min((xgi_p90 * 2.1) + (threat_p90 * 0.9), 6.2)
    else:
        attacking_pts = min((xgi_p90 * 1.5) + (threat_p90 * 0.4), 6.2)

    fdr = float(fdr_val if fdr_val is not None else 3.0)
    fdr_nudge = (1.0 + ((3.0 - fdr) * 0.05)) if fdr <= 3.0 else (1.0 - ((fdr - 3.0) * 0.11))

    opp_level_nudge = 1.0
    if opp_id and int(opp_id) in team_strength_map:
        s = team_strength_map[int(opp_id)]
        rating = (s["defence_home"] if not is_home else s["defence_away"]) if pos in ["FWD", "MID", "FORWARD", "MIDFIELDER"] else (s["attack_home"] if not is_home else s["attack_away"])
        diff = 1120.0 - rating
        opp_level_nudge = max(0.82, min(1.08, 1.0 + (diff / 2800.0 if diff >= 0 else diff / 1600.0)))

    opp_scored = float(opp_scored_rate if opp_scored_rate is not None else 1.2)
    opp_conceded = float(opp_conceded_rate if opp_conceded_rate is not None else 1.2)

    if pos in ["FWD", "MID", "FORWARD", "MIDFIELDER"]:
        diff_c = opp_conceded - 1.3
        opp_form_nudge = max(0.84, min(1.08, 1.0 + (diff_c * 0.06 if diff_c >= 0 else diff_c * 0.12)))
    else:
        diff_s = 1.2 - opp_scored
        opp_form_nudge = max(0.84, min(1.08, 1.0 + (diff_s * 0.06 if diff_s >= 0 else diff_s * 0.12)))

    fixture_factor = max(0.62, min(1.22, fdr_nudge * opp_level_nudge * opp_form_nudge))
    cs_base = 3.5 if pos in ["GKP", "DEF", "GOALKEEPER", "DEFENDER"] else (0.8 if pos in ["MID", "MIDFIELDER"] else 0.0)
    defensive_pts = cs_base * (0.75 + 0.25 * fixture_factor) * 0.5

    influence_pts = min(influence_p90 / 28.0, 1.2)
    bps_pts = min(bps_p90 / 35.0, 1.2)
    appearance_pts = 2.0 if minutes_ratio >= 0.5 else (1.0 if minutes_ratio > 0 else 0.0)

    raw_upside = attacking_pts + defensive_pts + influence_pts + bps_pts
    pts = appearance_pts + (raw_upside * confidence * fixture_factor * own_team_mult)

    if pos in ["FWD", "MID", "FORWARD", "MIDFIELDER"] and opp_conceded >= 1.8:
        pts += 0.15
    if pos in ["DEFENDER", "DEF", "GOALKEEPER", "GKP"] and opp_scored <= 0.8:
        pts += 0.15

    return round(max(0.0, min(pts, 15.0)), 2)


def calculate_predicted_points(row):
    return score_single_fixture(
        row=row,
        opp_id=row.get("upcoming_opponent_team_id"),
        is_home=bool(row.get("next_fixture_is_home", True)),
        fdr_val=row.get("next_fixture_fdr", 3.0),
        opp_scored_rate=row.get("opp_goals_scored_per_match", 1.2),
        opp_conceded_rate=row.get("opp_goals_conceded_per_match", 1.2),
        own_team_mult=row.get("own_team_form_mult", 1.0),
    )


def calculate_next_3_gw_points(row, window=5):
    team_id = row.get("team")
    if not team_id or pd.isna(team_id) or not future_fixtures:
        return 0.0, 0.0

    tid = int(team_id)
    upcoming = [f for f in future_fixtures if f.get("team_h") == tid or f.get("team_a") == tid][:3]
    if not upcoming:
        return 0.0, 0.0

    own_mult = float(row.get("own_team_form_mult", 1.0) or 1.0)
    total_3gw = 0.0
    for fix in upcoming:
        is_home = fix.get("team_h") == tid
        opp_id = fix.get("team_a") if is_home else fix.get("team_h")
        fdr_val = fix.get("team_h_difficulty", 3) if is_home else fix.get("team_a_difficulty", 3)
        _, opp_scored, opp_conceded = calculate_recent_opponent_stats(opp_id, past_fixtures, window=window)
        total_3gw += score_single_fixture(row, opp_id, is_home, fdr_val, opp_scored, opp_conceded, own_mult)

    return round(total_3gw, 2), round(total_3gw / len(upcoming), 2)


df_players["predicted_gw_points"] = df_players.apply(calculate_predicted_points, axis=1)
next_3_pred = df_players.apply(lambda r: calculate_next_3_gw_points(r, window=rolling_window_size), axis=1)
df_players["predicted_3gw_points"] = [x[0] for x in next_3_pred]
df_players["predicted_3gw_avg"] = [x[1] for x in next_3_pred]

# --- 4. APPLY FILTERING ---
filtered_df = df_players.copy()
if selected_position != "All":
    filtered_df = filtered_df[filtered_df["position"] == selected_position]
filtered_df = filtered_df[filtered_df["now_cost"] <= max_price]
filtered_df = filtered_df[filtered_df["dynamic_fdr"] <= max_fdr]
filtered_df = filtered_df[(filtered_df["own_team_avg_gf"] >= min_own_team_gf) & (filtered_df["own_team_avg_ga"] <= max_own_team_ga)]
if no_goals_or_assists:
    filtered_df = filtered_df[filtered_df["goal_involvements"] == 0]
if favorable_stack_only:
    filtered_df = filtered_df[filtered_df["has_fixture_stack"] == True]
if leaky_defenses_only:
    filtered_df = filtered_df[filtered_df["opponent_vulnerability"] > 1.2]
if blunt_attacks_only:
    filtered_df = filtered_df[filtered_df["opp_goals_scored_per_match"] < 1.0]
if min_minutes > 0:
    filtered_df = filtered_df[filtered_df["minutes"] >= min_minutes]
if min_form > 0:
    filtered_df = filtered_df[filtered_df["form"] >= min_form]

if metric_mode == "Total Accumulation":
    for col, thresh in [
        ("influence", min_influence), ("threat", min_threat), ("creativity", min_creativity),
        ("expected_goal_involvements", min_xgi), ("defensive_contributions", min_def_contrib),
        ("bonus", min_bonus), ("bps", min_bps),
    ]:
        if thresh > 0:
            filtered_df = filtered_df[filtered_df[col] >= thresh]
else:
    for col, thresh in [
        ("influence_per_90", min_influence), ("threat_per_90", min_threat), ("creativity_per_90", min_creativity),
        ("xgi_per_90", min_xgi), ("def_contrib_per_90", min_def_contrib),
        ("bonus_per_90", min_bonus), ("bps_per_90", min_bps),
    ]:
        if thresh > 0:
            filtered_df = filtered_df[filtered_df[col] >= thresh]

filtered_df["Player"] = filtered_df["first_name"] + " " + filtered_df["second_name"]


def get_transfer_action(row, horizon_mode="Next 1 GW", scope="Season Totals", window_size=5):
    pred_per_gw = (
        float(row.get("predicted_3gw_points", 0.0) or 0.0) / 3.0
        if horizon_mode == "Next 3 GWs (Total)"
        else float(row.get("predicted_gw_points", 0.0) or 0.0)
    )
    trend_delta = float(row.get("form_trend_delta", 0.0) or 0.0)
    form_val = (
        float(row.get("total_points", 0.0) or 0.0) / float(window_size)
        if (scope == "Last X Gameweeks" and window_size > 0)
        else float(row.get("form", 0.0) or 0.0)
    )
    fdr_val = float(row.get("dynamic_fdr", 3.0) or 3.0)
    vuln_val = float(row.get("opponent_vulnerability", 1.0) or 1.0)
    has_stack = bool(row.get("has_fixture_stack", False))
    mins_val = float(row.get("minutes", 0.0) or 0.0)

    score = 0.0
    if trend_delta > 0.10:
        score += 0.10
    elif trend_delta < -0.10:
        score -= 0.10

    if form_val >= 5.0:
        score += 0.75
    elif form_val < 2.7:
        score -= 0.75

    if fdr_val <= 2.6:
        score += 1.0
    elif fdr_val <= 2.8:
        score += 0.75
    elif fdr_val <= 3.0:
        score += 0.5
    elif fdr_val >= 3.6:
        score -= 1.0

    if vuln_val > 1.2:
        score += 0.5
    if has_stack:
        score += 0.5

    if pred_per_gw >= 5.0:
        score += 0.75
    elif pred_per_gw < 3.5:
        score -= 0.75

    min_mins_threshold = 0.0 if (app_mode == "Backtest Completed GW" and backtest_gw == 1) else min(180.0, window_size * 45.0)
    if mins_val < min_mins_threshold:
        score -= 0.5

    if score >= 1.25:
        return "🟢 Buy"
    if score <= -1.0:
        return "🔴 Sell"
    return "🟡 Hold"


filtered_df["transfer_action"] = filtered_df.apply(
    lambda r: get_transfer_action(r, forecast_horizon_mode, data_scope, rolling_window_size),
    axis=1,
)

player_search = st.text_input("🔎 Search Player(s)", placeholder="e.g., Saka, Van Hecke, Palmer...")
if player_search.strip():
    terms = [t.strip() for t in player_search.split(",") if t.strip()]
    if terms:
        mask = pd.Series(False, index=filtered_df.index)
        for term in terms:
            mask = mask | filtered_df["Player"].str.contains(term, case=False, na=False)
        filtered_df = filtered_df[mask]

if app_mode == "Backtest Completed GW" and "actual_gw_points" in filtered_df.columns and not filtered_df.empty:
    filtered_df["actual_gw_points"] = pd.to_numeric(filtered_df["actual_gw_points"], errors="coerce").fillna(0)
    filtered_df["actual_3gw_points"] = pd.to_numeric(filtered_df["actual_3gw_points"], errors="coerce").fillna(0)
    filtered_df["gw_error"] = (filtered_df["actual_gw_points"] - filtered_df["predicted_gw_points"]).round(2)

    st.markdown("---")
    st.subheader(f"🧪 Backtest Summary — GW {backtest_gw} (Shortlist n={len(filtered_df)})")
    mae = (filtered_df["gw_error"].abs()).mean()
    bias = filtered_df["gw_error"].mean()
    corr = filtered_df["predicted_gw_points"].corr(filtered_df["actual_gw_points"])
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("MAE (1-GW)", f"{mae:.2f} pts")
    m2.metric("Bias (Actual - Pred)", f"{bias:+.2f} pts")
    m3.metric("Correlation (r)", f"{corr:.2f}" if pd.notna(corr) else "N/A")
    m4.metric("Avg Actual GW Pts", f"{filtered_df['actual_gw_points'].mean():.2f}")

    verdict_summary = (
        filtered_df.groupby("transfer_action", dropna=False)
        .agg(
            Players=("Player", "count"),
            Avg_Pred=("predicted_gw_points", "mean"),
            Avg_Actual_1GW=("actual_gw_points", "mean"),
            Avg_Actual_3GW=("actual_3gw_points", "mean"),
        )
        .round(2)
        .reset_index()
    )
    st.dataframe(verdict_summary, use_container_width=True)

# --- TOP KPI SUMMARY CARDS ---
if not filtered_df.empty:
    st.markdown("---")
    kpi1, kpi2, kpi3 = st.columns(3)
    top_scorer = filtered_df.sort_values(by=active_pred_col, ascending=False).iloc[0]
    kpi1.metric(f"🔥 Top Predicted ({forecast_horizon_mode})", f"{top_scorer['Player']} ({top_scorer['team_name']})", f"{top_scorer[active_pred_col]} pts")

    budget_pool = filtered_df[filtered_df["now_cost"] <= 6.5]
    if not budget_pool.empty:
        best_budget = budget_pool.sort_values(by=active_pred_col, ascending=False).iloc[0]
        kpi2.metric("💎 Top Budget Pick (≤ £6.5m)", f"{best_budget['Player']} (£{best_budget['now_cost']}m)", f"{best_budget[active_pred_col]} pts")
    else:
        kpi2.metric("💎 Top Budget Pick", "None in filter", "0 pts")

    softest_def = filtered_df.sort_values(by="opponent_vulnerability", ascending=False).iloc[0]
    opp_name = softest_def["upcoming_opponent_name"] if pd.notna(softest_def["upcoming_opponent_name"]) else "Unknown"
    kpi3.metric("🎯 Best Fixture Target", f"{softest_def['Player']} vs {opp_name}", f"Def. Vulnerability: {softest_def['opponent_vulnerability']}")
    st.markdown("---")

desired_display_columns = [
    "Player", "transfer_action", "team_name", "position", "now_cost",
    "predicted_gw_points", "actual_gw_points", "gw_error",
    "predicted_3gw_points", "actual_3gw_points",
    "own_team_att_def_str", "Favorable Run Flag", "form_status", "form_trend_delta",
    "opponent_vulnerability", "opp_goals_scored_per_match", "opp_goals_conceded_per_match",
    "dynamic_fdr", "form", "total_points", "points_per_90", "goal_involvements",
    "expected_goal_involvements", "clean_sheets", "defensive_contributions",
    "threat", "creativity", "influence", "bonus", "minutes", "selected_by_percent",
]
display_columns = [c for c in desired_display_columns if c in filtered_df.columns]
filtered_df = filtered_df.sort_values(by=[active_pred_col, "form"], ascending=[False, False]).reset_index(drop=True)

st.subheader(f"Matching Shortlist ({len(filtered_df)} players found — {app_mode})")

if not filtered_df.empty:
    renamed_df = filtered_df[display_columns].rename(columns={
        "transfer_action": "Verdict",
        "team_name": "Team",
        "position": "Pos",
        "now_cost": "Price (£m)",
        "predicted_gw_points": "Predicted GW Pts",
        "actual_gw_points": f"Actual GW {backtest_gw} Pts" if backtest_gw else "Actual GW Pts",
        "gw_error": "Error (Act-Pred)",
        "predicted_3gw_points": "Predicted 3-GW Pts",
        "actual_3gw_points": f"Actual GW {backtest_gw}..{backtest_gw+2} Pts" if backtest_gw else "Actual 3-GW Pts",
        "own_team_att_def_str": f"Team Form (Last {int(team_form_gws)})",
        "Favorable Run Flag": "Fixture Stack Run",
        "form_status": "Form Trend",
        "form_trend_delta": "Trend Delta (+/-)",
        "opponent_vulnerability": "Opp. Vulnerability",
        "opp_goals_scored_per_match": "Opp. Goals Scored",
        "opp_goals_conceded_per_match": "Opp. Goals Conceded",
        "dynamic_fdr": f"Next {fixture_horizon} FDR",
        "form": "Form",
        "total_points": "Points",
        "points_per_90": "Pts/90",
        "goal_involvements": "G+A",
        "expected_goal_involvements": "xGI",
        "clean_sheets": "Clean Sheets",
        "defensive_contributions": "Def Contrib",
        "threat": "Threat",
        "creativity": "Creativity",
        "influence": "Influence",
        "bonus": "Bonus",
        "minutes": "Mins",
        "selected_by_percent": "Ownership %",
    })
    st.dataframe(renamed_df, use_container_width=True)
else:
    st.warning("No players match this exact combination of filters.")
