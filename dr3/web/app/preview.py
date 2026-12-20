"""Additive DR2-style design preview.

These routes render on the separate ``dr2_base.html`` template so the new DiRT
Rally 2.0 UI kit can be developed without touching the live site. They are
intentionally non-indexable (not in ``INDEXABLE_ENDPOINTS``) and use clearly
sample data. See ``docs/notes/redesign_plan.md``."""
from flask import Blueprint, redirect, render_template, url_for

preview_bp = Blueprint('preview', __name__)

# Fictional sample rows (names/times are made up), mirroring the style guide's
# DR3 leaderboard example so the page reads like the real thing.
_ROWS = [
    {'pos': '01', 'driver': 'R. Lindqvist', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': '03:08.114', 'diff': '—'},
    {'pos': '02', 'driver': 'M. Ferreira', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': '03:09.540', 'diff': '+00:01.426'},
    {'pos': '03', 'driver': 'J. Okafor', 'car': 'Peugeot 405 T16 Pikes Peak', 'time': '03:11.002', 'diff': '+00:02.888'},
    {'pos': '04', 'driver': 'T. Novak', 'car': 'Audi Sport quattro S1 Pikes Peak', 'time': '03:12.377', 'diff': '+00:04.263'},
    {'pos': '05', 'driver': 'Agersi', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': '03:13.090', 'diff': '+00:04.976', 'you': True},
    {'pos': '06', 'driver': 'K. Haraldsen', 'car': 'Peugeot 205 T16 Pikes Peak', 'time': '03:14.661', 'diff': '+00:06.547'},
    {'pos': '07', 'driver': 'D. Moreau', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': '03:15.208', 'diff': '+00:07.094'},
    {'pos': '08', 'driver': 'P. Szabo', 'car': 'Peugeot 405 T16 Pikes Peak', 'time': '03:17.344', 'diff': '+00:09.230'},
    {'pos': '09', 'driver': 'A. Castillo', 'car': 'Audi Sport quattro S1 Pikes Peak', 'time': '03:19.950', 'diff': '+00:11.836'},
    {'pos': '10', 'driver': 'L. Brandt', 'car': 'Peugeot 208 T16 Pikes Peak', 'time': 'DNF', 'diff': '—'},
]


@preview_bp.get('/preview')
def index():
    return redirect(url_for('preview.leaderboard'))


@preview_bp.get('/preview/leaderboard')
def leaderboard():
    return render_template('dr2_leaderboard.html', rows=_ROWS, entries=len(_ROWS))
