"""Post-swap render check: the DR2 site owns the root, the old design lives under /old.

Boots the Flask app against a throwaway SQLite DB using the same env as
smoke_test.py, then verifies:
  * every root DR2 page renders with the dr2-backdrop body class,
  * every /old/* page renders the old design (style.css link, no dr2 backdrop),
  * legacy /preview/* URLs 301-redirect to their new root locations.

Usage:
    python tools/render_preview.py [PATH ...]   # default = the full swap matrix
"""
import os
import sys

# (path, expected status) for pages that must render in place (no redirect).
DR2_ROOT_PAGES = [
    ('/', 200),
    ('/login', 200),
    ('/register', 200),
    ('/forgot_password', 200),
    ('/clubs', 200),
    ('/leaderboard', 200),
    ('/vehicles', 200),
    ('/drivers', 200),
    ('/install', 200),
    ('/about', 200),
]

OLD_PAGES = [
    ('/old/', 200),
    ('/old/clubs', 200),
    ('/old/login', 200),
    ('/old/register', 200),
    ('/old/install', 200),
    ('/old/about', 200),
    ('/old/leaderboard', 200),
    ('/old/vehicles', 200),
    ('/old/drivers', 200),
]

# Legacy pre-swap preview URLs -> where they must 301.
LEGACY_REDIRECTS = [
    ('/preview', '/'),
    ('/preview/home', '/'),
    ('/preview/forgot_password', '/forgot_password'),
    ('/preview/api/recent-times', '/api/home/recent-times'),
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
    paths = argv[1:] or [p for p, _ in DR2_ROOT_PAGES + OLD_PAGES]
    _env()
    if os.path.exists(DB_PATH):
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
        has_old_css = 'css/style.css' in body
        print(f'{p}: {r.status_code} backdrop={has_backdrop} old-css={has_old_css}')
        if p.startswith('/old/'):
            good = r.status_code == 200 and has_old_css and not has_backdrop
        else:
            good = r.status_code == 200 and has_backdrop
        ok = ok and good

    for src, want in LEGACY_REDIRECTS:
        r = client.get(src, follow_redirects=False)
        loc = r.headers.get('Location', '')
        good = r.status_code == 301 and loc.split('?')[0] == want
        print(f'{src}: {r.status_code} -> {loc} (want 301 -> {want})')
        ok = ok and good

    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
