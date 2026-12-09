"""NBA picks site: password, one button for today's limit orders, a suggested parlay, and the record.

Reads latest.json and record.json from a secret GitHub Gist that the bot (publish_picks.py) writes.
Secrets (Streamlit Cloud -> app -> Settings -> Secrets, or .streamlit/secrets.toml locally):
  APP_PASSWORD = "..."
  GIST_ID      = "..."
  GITHUB_TOKEN = "..."     # gist scope
"""
import hmac
import json
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="NBA Picks", page_icon="🏀", layout="wide")
PT = ZoneInfo("America/Los_Angeles")
LO, HI = 0.55, 0.85                 # price range that has made money
STAT_WORD = {"rebounds": "reb", "assists": "ast", "threes": "3PM", "points": "pts", "pra": "PRA"}


# ---------------------------------------------------------------- data
def _fee(p):
    return 0.0175 * p * (1 - p)     # Kalshi maker fee


GH = "https://api.github.com/gists/"
FRESH_MIN = 30                      # picks newer than this are shown without rerunning the model
PC_TIMEOUT = 90                     # seconds to wait for the PC to pick up a request


def _gh_headers():
    return {"Authorization": f"Bearer {st.secrets['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}


def gist_files():
    """All gist files, uncached (used while waiting for the PC)."""
    r = requests.get(GH + st.secrets["GIST_ID"], headers=_gh_headers(), timeout=20)
    r.raise_for_status()
    return r.json()["files"]


def read(files, name):
    f = files.get(name)
    if not f:
        return None
    text = requests.get(f["raw_url"], timeout=20).text if f.get("truncated") else f["content"]
    try:
        return json.loads(text)
    except ValueError:
        return None


@st.cache_data(ttl=60, show_spinner=False)
def load(name):
    return read(gist_files(), name)


def send_request():
    rid = uuid.uuid4().hex[:12]
    r = requests.patch(GH + st.secrets["GIST_ID"], headers=_gh_headers(), timeout=20,
                       json={"files": {"request.json": {"content": json.dumps({"id": rid, "at": time.time()})}}})
    r.raise_for_status()
    return rid


def verdict(px):
    if px < LO:
        return "skip · under 55¢"
    if px >= HI:
        return "skip · 85¢+"
    return "✅ post"


def _pick5(c, key):
    """Top 5 legs by `key`, one leg per player, no more than 3 from one game."""
    legs, players, per_game = [], set(), {}
    many_games = c["game"].nunique() > 1
    for r in c.sort_values(key, ascending=False).itertuples():
        if r.player in players or (many_games and per_game.get(r.game, 0) >= 3):
            continue
        legs.append(r)
        players.add(r.player)
        per_game[r.game] = per_game.get(r.game, 0) + 1
        if len(legs) == 5:
            break
    return legs


def preferred_parlays(df):
    """Three 5-leg parlays from today's picks, using what has worked so far:
    assists > rebounds > threes, 3+/4+ rebounds and 2+ threes have done worst."""
    c = df[(df["side"] == "YES") & (df["px"] >= LO) & (df["px"] < 0.92)].copy()
    if c.empty:
        return {}
    w = c["stat"].map({"ast": 1.06, "reb": 1.03, "3PM": 1.0}).fillna(0.95)
    w = w.where(~((c["stat"] == "reb") & c["line"].isin([3, 4])), 0.90)
    w = w.where(~((c["stat"] == "3PM") & (c["line"] >= 2)), 0.92)
    c["value"] = c["model"] / c["px"] * w
    c["safe"] = c["model"] * w
    out = {"Safest": _pick5(c, "safe"),
           "Best value": _pick5(c[c["px"] < HI], "value"),
           "Bigger payout": _pick5(c[c["px"] < 0.78], "value")}
    seen, uniq = set(), {}
    for name, legs in out.items():
        sig = frozenset(r.ticker for r in legs)
        if len(legs) >= 3 and sig not in seen:
            seen.add(sig)
            uniq[name] = legs
    return uniq


def summary(g):
    cost = (g["px"] + _fee(g["px"])).sum()
    pnl = (g["won"] * 1 - (g["px"] + _fee(g["px"]))).sum()
    n = len(g)
    return pd.Series({"bets": n, "won": int(g["won"].sum()), "win %": g["won"].mean(),
                      "needed %": g["px"].mean(), "profit $": pnl, "return": pnl / cost if cost else 0})


# ---------------------------------------------------------------- password
def gate():
    if st.session_state.get("ok"):
        return True
    st.title("🏀 NBA Picks")
    pw = st.text_input("Password", type="password")
    if pw:
        if hmac.compare_digest(pw, st.secrets["APP_PASSWORD"]):
            st.session_state["ok"] = True
            st.rerun()
        st.error("Wrong password.")
    return False


if not gate():
    st.stop()

# ---------------------------------------------------------------- page
st.title("🏀 NBA Picks")
today_tab, parlay_tab, record_tab = st.tabs(["Today's picks", "Parlay", "Record"])

def render(doc):
    today = datetime.now(PT).date().isoformat()
    made = datetime.fromtimestamp(doc["generated"], PT).strftime("%a %b %d, %I:%M %p PT")
    if doc["day"] != today:
        st.warning(f"These are the last picks, from {doc['day']} — not today's.")
    st.caption(f"Made {made} · limit orders, 1 contract each · cancel any unfilled at the time shown")
    df = pd.DataFrame(doc["picks"])
    st.session_state["picks"] = df
    if df.empty:
        st.info("No limit orders today — nothing met the rules.")
        return
    only = st.toggle("Only show 55–85¢ (the range that has made money)", value=True)
    view = df[(df["px"] >= LO) & (df["px"] < HI)] if only else df
    a, b, c = st.columns(3)
    a.metric("Orders", len(view))
    b.metric("Games", view["game"].nunique())
    c.metric("Cost if all fill", f"${(view['px'] * view['contracts']).sum():.2f}")
    for game, g in view.groupby("game", sort=False):
        st.subheader(f"{game} · {g['tip'].iloc[0]}")
        t = pd.DataFrame({
            "Prop": [f"{p} {ln}+ {s_} ({tm})" for p, ln, s_, tm in zip(g["player"], g["line"], g["stat"], g["team"])],
            "Limit buy": [f"{sd} @ {px * 100:.0f}¢" for sd, px in zip(g["side"], g["px"])],
            "Bid / ask": [f"{bi * 100:.0f} / {ak * 100:.0f}¢" for bi, ak in zip(g["bid"], g["ask"])],
            "Model": g["model"].map("{:.0%}".format),
            "Edge": g["edge"].map(lambda x: f"+{x * 100:.0f}¢"),
            "Strategies": [f"{n}/{m}" for n, m in zip(g["n_strats"], g["n_rules"])],
            "Cancel at": g["cancel"],
            "": g["px"].map(verdict),
        })
        st.dataframe(t, hide_index=True, width="stretch")


@st.fragment(run_every=5)
def wait_for_pc():
    """Polls the gist while the PC runs the model; reruns the page when the new picks are in."""
    rid = st.session_state.get("waiting")
    if not rid:
        return
    try:
        files = gist_files()
    except Exception as e:  # noqa: BLE001
        st.warning(f"Checking… ({e})")
        return
    status = read(files, "status.json") or {}
    beat = read(files, "watcher.json") or {}
    waited = time.time() - st.session_state.get("asked_at", time.time())
    mine = status.get("request_id") == rid
    if mine and status.get("state") == "done":
        st.session_state["doc"] = read(files, "latest.json")
        st.session_state["waiting"] = None
        load.clear()
        st.rerun()
    elif mine and status.get("state") == "error":
        st.session_state["waiting"] = None
        st.error(f"The model hit an error on your PC: {status.get('msg', '')}")
    elif mine and status.get("state") == "running":
        secs = int(time.time() - status.get("started", time.time()))
        st.info(f"⏳ Running the model on your PC… {secs // 60}:{secs % 60:02d}. "
                "This usually takes a few minutes; the picks appear here when it's done.")
    elif waited > PC_TIMEOUT and time.time() - beat.get("at", 0) > 600:
        st.session_state["waiting"] = None
        st.error("Your PC isn't answering — it's probably off, asleep, or the watcher isn't running. "
                 "Use **Show last picks** to see the most recent list.")
    else:
        st.info("📨 Sent to your PC… waiting for it to start.")


with today_tab:
    c1, c2, _ = st.columns([1, 1, 3])
    if c1.button("🏀 NBA picks", type="primary", disabled=bool(st.session_state.get("waiting"))):
        try:
            doc = read(gist_files(), "latest.json")
            today = datetime.now(PT).date().isoformat()
            if doc and doc.get("day") == today and time.time() - doc.get("generated", 0) < FRESH_MIN * 60:
                st.session_state["doc"] = doc            # made in the last 30 min: show it right away
            else:
                st.session_state["waiting"] = send_request()
                st.session_state["asked_at"] = time.time()
                st.session_state["doc"] = None
        except Exception as e:  # noqa: BLE001
            st.error(f"Couldn't reach the picks store: {e}")
    if c2.button("Show last picks"):
        load.clear()
        st.session_state["doc"] = load("latest.json")
        if not st.session_state["doc"]:
            st.info("No picks have been posted yet.")
    if st.session_state.get("waiting"):
        wait_for_pc()
    elif st.session_state.get("doc"):
        render(st.session_state["doc"])
    else:
        st.caption("Press **NBA picks** to run today's model. If picks were made in the last 30 minutes "
                   "they show right away.")

with parlay_tab:
    df = st.session_state.get("picks")
    if df is None:
        st.info("Press **NBA picks** first.")
    elif df.empty:
        st.info("No picks today.")
    else:
        parlays = preferred_parlays(df)
        if not parlays:
            st.info("Not enough picks today for a parlay.")
        for name, legs in parlays.items():
            price = model = 1.0
            rows = []
            for r in legs:
                price *= r.px
                model *= r.model
                rows.append({"Leg": f"{r.player} {r.line}+ {r.stat} ({r.team})", "Game": r.game,
                             "Price": f"{r.px * 100:.0f}¢", "Model": f"{r.model:.0%}"})
            st.subheader(f"{name} · {len(legs)} legs")
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
            a, b, c = st.columns(3)
            a.metric("Market price", f"{price:.0%}", f"pays ~{1 / price:.1f}x", delta_color="off")
            b.metric("Model chance", f"{model:.0%}")
            c.metric("Model vs market", f"{model / price:.2f}x")
        if parlays:
            st.caption("Safest = highest chance all legs hit · Best value = most model edge per leg · "
                       "Bigger payout = cheaper legs, bigger payout. Assists and 2+ rebounds are favored; "
                       "one leg per player. Check the Kalshi combo price against the market price before buying.")

with record_tab:
    try:
        rec = load("record.json")
    except Exception as e:  # noqa: BLE001
        rec = None
        st.error(f"Couldn't load the record: {e}")
    if not rec or not rec.get("rows"):
        st.info("No graded results yet — run `python nba_props_ml.py report` after the games.")
    else:
        r = pd.DataFrame(rec["rows"])
        r = r[r["result"].isin(["yes", "no"])].copy()
        r["won"] = ((r["side"] == "YES") & (r["result"] == "yes") | (r["side"] == "NO") & (r["result"] == "no")).astype(int)
        r["stat"] = r["stat"].map(lambda s: STAT_WORD.get(s, s))
        r["price band"] = pd.cut(r["px"], [0, .55, .70, .85, 1.01], right=False,
                                 labels=["under 55¢", "55–70¢", "70–85¢", "85¢+"])
        st.caption("Return = if every order had filled at its limit price, after maker fees. "
                   "Real fills are a small subset.")
        fmt = {"win %": "{:.0%}", "needed %": "{:.0%}", "profit $": "{:+.2f}", "return": "{:+.1%}"}
        tot = summary(r)
        a, b, c = st.columns(3)
        a.metric("Graded bets", int(tot["bets"]))
        b.metric("Win rate", f"{tot['win %']:.0%}", f"needed {tot['needed %']:.0%}", delta_color="off")
        c.metric("Return", f"{tot['return']:+.1%}", f"{tot['profit $']:+.2f} $", delta_color="off")
        st.subheader("By night")
        st.dataframe(r.groupby("day").apply(summary).sort_index(ascending=False).style.format(fmt),
                     width="stretch")
        l, rgt = st.columns(2)
        l.subheader("By price")
        l.dataframe(r.groupby("price band", observed=True).apply(summary).style.format(fmt), width="stretch")
        rgt.subheader("By stat")
        rgt.dataframe(r.groupby("stat").apply(summary).style.format(fmt), width="stretch")
