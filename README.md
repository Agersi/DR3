# DR3

DR3 is the **backend server for [LegacyOverhaul (LO)](https://byagersi.com/rally/install)**, a mod for **DiRT Rally 2.0**. It is a fully working club / leaderboard website plus game API that the LO mod talks to **directly** — there is no client app and nothing to keep running on your PC. You set your DR3 token once inside the mod, and from then on clubs, time trials, splits and stage results are sent straight to the server over HTTPS.

Live instance: <https://byagersi.com/rally>

## What it does

- **Clubs & championships** — create rally and rallycross events with a web
  builder: per-championship scoring (WRC, Group B, or Codemasters
  field-size formula), power-stage bonus points, Multi-Location Rally (one
  car-select, vehicle state carried between rallies) and Rally Season modes.
- **Leaderboards** — per-event championship boards plus global time-trial
  boards, with an optional physics-model filter (orig / rev / epm).
- **Stats** — sector times, tyre compounds, tyre wear, damage, input and
  camera per run; ghost data (GHST v7) recorded alongside every best time.
- **In-game account flow** — register and log in from inside the game via the
  LO mod, or on the website.
- **Community site** — club browser, driver profiles, vehicle gallery and a
  DiRT Rally 2.0-styled frontend, all served from one Flask backend.

## Getting started (players)

1. Download LegacyOverhaul and install it into your DiRT Rally 2.0 folder
   (see the [install page](https://byagersi.com/rally/install)).
2. Create a DR3 account — on the website or in-game via the LO mod.
3. Copy your **DR3 token** from your account page into the LO mod settings.
4. Play — every stage you run lands on the server automatically.

You can use LegacyOverhaul without a DR3 account — the mod works standalone.
Without a DR3 token, however, clubs will not work and time-trial times with
modded content will not upload.

## How it works

The LO DLL points straight at `https://byagersi.com/rally` (Let's Encrypt
443). Your DR3 token (`dr3_xxx`) is how the game authenticates you:

```
DR2 + LegacyOverhaul mod, running on each player's PC
   │ LO DLL rewrites club / TT traffic → HTTPS to https://byagersi.com/rally
   │ auth = the player's DR3_token set in the LO mod (dr3_xxx):
   │        X-EgoNet-SessionID on /lo/ EgoNet calls, Bearer on REST calls
   ▼
Web backend (Flask app factory, dr3/web/)
 ├─ /lo/<physics>/<route>/...   EgoNet binary channel — clubs, TTs, splits/ghost, leaderboards
 └─ /api/game/...               REST JSON channel — stage begin/complete, stage detail,
                                time-trial submit, profile, garage, …
      └─ MySQL database `dr3`
```

## Repository layout

| Path | Role |
|---|---|
| `dr3/web/` | Flask web backend (app factory in `web/app/`), templates, static assets, tests |
| `dr3/web/smoke_test.py`, `render_check.py` | End-to-end smoke test + full page-render pass |
| `dr3/dr2server/` | Legacy local-server code — only `game_data.py` (car/stage tables) and `dispatcher.py` are still imported by the web app; everything else is kept for reference |

## Development

```bash
cd dr3/web
python -m venv .venv && .venv\Scripts\activate     # Windows
pip install -r requirements.txt

# run locally
flask --app "app:create_app()" run

# test (throwaway SQLite; "ALL SMOKE TESTS PASSED" is the gate)
python smoke_test.py
python render_check.py
```

The web app needs a MySQL database (`DATABASE_URL`) plus `SECRET_KEY`,
`SITE_URL` and email settings in its environment — see the `Config` class in
`dr3/web/app/config.py` for the full list. GitHub Actions runs the
byte-compile, smoke and render checks on every push
(`.github/workflows/ci.yml`).

## License

[MIT](LICENSE) — independent fan-run community project. DiRT Rally 2.0 is a
trademark of its respective owners; DR3 is not affiliated with or endorsed by
Codemasters or the game's developers.
