#!/usr/bin/env python3
"""Deactivate a test-club championship (sets active=0; keeps the row for history).

Usage (VPS):
    /opt/dr3/.venv/bin/python cancel_test_event.py EVENT_ID [--club club-302ec2f1]

Safety: only deactivates events that belong to --club (the sandbox Test Club by
default) — a wrong event id in a real club is refused.
"""
import argparse
import os
import sys


def main() -> int:
    ap = argparse.ArgumentParser(description='deactivate a test-club event')
    ap.add_argument('event_id', help='event id to deactivate')
    ap.add_argument('--club', default='club-302ec2f1',
                    help='the club the event must belong to (safety)')
    ap.add_argument('--webdir', default='/opt/dr3/web',
                    help='deployed web app dir (added to sys.path)')
    args = ap.parse_args()

    if not os.environ.get('DATABASE_URL'):
        env_file = os.path.join(args.webdir, '.env')
        if os.path.exists(env_file):
            with open(env_file) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        k, v = line.split('=', 1)
                        os.environ.setdefault(k.strip(), v.strip())
    sys.path.insert(0, args.webdir)

    from app import create_app
    from app.db import db
    from app.models import Event

    app = create_app()
    with app.app_context():
        event = db.session.get(Event, args.event_id)
        if event is None:
            print(f'event {args.event_id} not found')
            return 1
        if event.club_id != args.club:
            print(f'safety: {event.id} belongs to {event.club_id}, not {args.club}')
            return 1
        if not event.active:
            print(f'{event.id} is already inactive')
            return 0
        event.active = False
        db.session.commit()
        print(f'deactivated {event.id} "{event.name}" (ran until {event.end_time})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
