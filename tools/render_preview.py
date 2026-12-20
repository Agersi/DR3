"""Render-check the DR2 design-preview pages without a running server.

Boots the Flask app against a throwaway SQLite DB using the same env as
smoke_test.py, then GETs each given page path and prints the HTTP status plus
whether the expected DR2 markers are present. Reusable as more DR2 preview
pages are ported (Phase 1+ of the redesign).

Usage:
    python tools/render_preview.py [PATH ...]
    # default PATH = every /preview/* route below
"""
import os
import sys

DEFAULT_PATHS = [
    '/preview',
    '/preview/home',
    '/preview/login',
    '/preview/register',
    '/preview/clubs',
    '/preview/club',
    '/preview/event',
    '/preview/leaderboard',
    '/preview/vehicles',
    '/preview/drivers',
    '/preview/account',
    '/preview/install',
    '/preview/about',
]

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.abspath(os.path.join(HERE, '..', 'dr3', 'web'))
DB_PATH = os.path.join(WEB, 'render_preview.db')


def _env() -> None:
    # Mirror smoke_test.py's env so the app boots exactly as in the gate.
    os.environ['SECRET_KEY'] = 'smoke-test-key'
    os.environ['DATABASE_URL'] = f'sqlite:///{DB_PATH}'
    os.environ['CRON_API_KEY'] = 'smoke-cron-key'
    os.environ['DR3_DISABLE_CSRF'] = '1'
    os.environ['AUTO_JOIN_CLUB_ID'] = ''
    os.environ.pop('SESSION_COOKIE_SECURE', None)


def main(argv):
    paths = argv[1:] or DEFAULT_PATHS
    _env()
    if DB_PATH.endswith('.db') and os.path.exists(DB_PATH):
        os.unlink(DB_PATH)
    sys.path.insert(0, WEB)
    from app import create_app  # noqa: E402

    app = create_app()
    client = app.test_client()
    ok = True
    for p in paths:
        r = client.get(p, follow_redirects=True)
        body = r.get_data(as_text=True)
        has_backdrop = 'dr2-backdrop' in body
        has_table = 'dr2-table' in body
        print(f'{p}: {r.status_code} backdrop={has_backdrop} table={has_table}')
        if r.status_code != 200 or not has_backdrop:
            ok = False
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
