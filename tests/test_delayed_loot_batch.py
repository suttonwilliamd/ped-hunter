"""Real four-receipt delayed-loot batch: costs and averages stay plotted, totals reconcile.

Fixture: the user's 2026-11-18 03:03-03:09 hunt rows (combat/loot only). After K913's
shots and receipt, four loot receipts (K914-K917, 03:07:54-59) arrive with no outgoing
input between them. The log cannot pair those receipts with individual kills, so they
were frozen as an unsupported shared pool, which left a cost/average gap in the chart.
"""
from itertools import groupby
import json
from pathlib import Path

import pytest

from ped_hunter.activity_trend import ActivityTrendBuilder
from ped_hunter.hunt_attribution import HuntAttribution
from ped_hunter.hunt_trajectory import build_trajectory
from ped_hunter.storage import LoadoutRecord, Store

FIXTURE = Path(__file__).parent / 'data' / 'delayed_loot_four_receipts.json'
BATCH_TIMES = ['03:07:54', '03:07:55', '03:07:57', '03:07:59']
BATCH_RETURNS = [0.0037, 0.0055 + 0.0054, 0.0045 + 0.0218, 0.0093]


def _replay(tmp_path):
    """Ingest second by second, as live polling does, through a real Store."""
    rows = json.loads(FIXTURE.read_text(encoding='utf-8'))['rows']
    store = Store(tmp_path / 'replay.sqlite3')
    loadout_id = store.save_loadout(LoadoutRecord(None, 'Hyp', 'Hyperion Aurora PF-1 (L)',
                                                  cost_per_shot=0.01229), make_active=True)
    sid = store.start_session('hunt', loadout=store.get_loadout(loadout_id))
    builder, engine = ActivityTrendBuilder(0.75), HuntAttribution(store)
    points = engine.update(sid, builder.snapshot(), live=True)
    for _second, batch in groupby(rows, key=lambda row: row['timestamp']):
        for row in batch:
            store.add_event(sid, dict(row))
        with store.connect() as conn:
            builder.extend(conn.execute(
                'SELECT id, timestamp, kind, payload FROM events WHERE session_id = ? AND id > ? ORDER BY id',
                (sid, builder.last_event_id)))
        points = engine.update(sid, builder.snapshot(), live=True)
    return rows, store, sid, builder, points


def test_four_kills_then_four_loots_keep_cost_and_average_lines(tmp_path):
    rows, store, sid, builder, points = _replay(tmp_path)
    hunts = [p for p in points if p['kind'] == 'hunt']
    batch = [p for p in hunts if p['timestamp'][11:] in BATCH_TIMES]
    assert [p['timestamp'][11:] for p in batch] == BATCH_TIMES
    assert [p['loot'] for p in batch] == pytest.approx(BATCH_RETURNS)

    # No pairing or cost is invented: no input was recorded between these receipts.
    assert all(p['shot_count'] == 0 and p['cost'] == 0 for p in batch)
    assert all('ambiguous' in p['cost_status'] and p['cost_display'] == 'recorded' for p in batch)

    # Every looted group plots cost, average and return: no gap in any series.
    looted = [p for p in hunts if p['loot_events']]
    assert all(p['cost'] is not None and p['avg_cost'] is not None for p in looted)
    costs = [p['cost'] for p in hunts]
    for index, point in enumerate(hunts):
        assert point['avg_cost'] == pytest.approx(sum(costs[:index + 1]) / (index + 1))

    # Ordinary kill-then-loot groups keep their own recorded interval input.
    raw = builder.snapshot()
    ordinary = [(p, r) for p, r in zip(points, raw) if p['kind'] == 'hunt' and p['shot_count']]
    assert len(ordinary) >= 10
    assert all(p['cost'] == pytest.approx(r['cost']) and not p.get('cost_status') for p, r in ordinary)
    before = next(p for p in hunts if p['timestamp'].endswith('03:07:23'))
    assert before['cost'] == pytest.approx(12 * 0.01229)

    # Totals: everything booked is plotted exactly once; nothing is left pending.
    # Booked input is 1.75747 PED of shots plus 0.0532 PED of real heals (K912).
    booked = sum(row['payload'].get('shot_cost', 0) + row['payload'].get('healing_cost', 0) for row in rows)
    returns = sum(row['payload']['value'] for row in rows if row['kind'] == 'loot')
    session = next(s for s in store.list_all_sessions() if s.session_id == sid)
    assert session.hunting_cost == pytest.approx(booked, abs=1e-9)
    assert session.loot_value == pytest.approx(returns, abs=1e-9)
    assert sum(costs) + points.attribution_pending == pytest.approx(booked, abs=1e-9)
    assert points.attribution_pending == pytest.approx(0, abs=1e-9)
    assert sum(p['loot'] for p in hunts) == pytest.approx(returns, abs=1e-9)
    trajectory = build_trajectory(session, points)
    assert trajectory.cost == pytest.approx(session.hunting_cost)
    assert trajectory.loot == pytest.approx(session.loot_value)
    assert [g.cost for g in trajectory.groups] == pytest.approx(costs[:len(trajectory.groups)])


def test_reloaded_session_replays_the_same_lines_from_persisted_decisions(tmp_path):
    _rows, store, sid, builder, live_points = _replay(tmp_path)
    reloaded = HuntAttribution(store).update(sid, builder.snapshot(), live=False)
    keys = ('event_id', 'cost', 'avg_cost', 'loot', 'cost_status')
    assert [tuple(p.get(k) for k in keys) for p in reloaded] == [tuple(p.get(k) for k in keys) for p in live_points]
    assert reloaded.attribution_pending == pytest.approx(live_points.attribution_pending)
