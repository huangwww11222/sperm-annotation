"""Synthetic original frames exercise suggestions and their read-only API."""
import json

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from app import db, flow_store, main
from app.auth import sign_jwt
from app.services.body_proposal import _trace
from app.services.tail_direction import flow_stop, wet_tip

HEAD = (80, 100, 100, 120)


def frame_with_tail(tip_x):
    frame = np.full((260, 420), 160, np.uint8)
    tail = np.int32([(x, 110 + round(0.002 * (x - 99) ** 2)) for x in range(96, tip_x + 1)])
    cv2.polylines(frame, [tail], False, 84, 1, cv2.LINE_AA)
    return frame, tail[-1]


@pytest.mark.parametrize(("flow", "tip_x"), [(False, 229), (True, 153)])
def test_head_alone_yields_box_covering_a_curved_tail(flow, tip_x):
    frame, (x, y) = frame_with_tail(tip_x)
    result = _trace(frame, HEAD, [], flow=flow)
    assert result['reason'] is None
    left, top, right, bottom = result['bbox']
    assert left <= HEAD[0] < HEAD[2] <= right
    assert top <= HEAD[1] < HEAD[3] <= bottom
    assert left <= x <= right and top <= y <= bottom
    assert any(abs(px - x) < 8 and abs(py - y) < 8 for px, py in result['tail'])


def test_neighbor_box_blocks_a_path_and_flat_frame_withholds():
    frame, _ = frame_with_tail(229)
    mask = [(130, 99, 154, 124)]
    result = _trace(frame, HEAD, mask, flow=False)
    assert result['bbox'] is None or result['bbox'][2] < 153
    blank = np.full_like(frame, 160)
    assert _trace(blank, HEAD, [], flow=False) == {'bbox': None, 'tail': [], 'reason': 'no_trace'}


@pytest.mark.parametrize('invert', [False, True])
def test_high_resolution_flow_follows_fading_tail_beyond_old_radius(invert):
    frame = np.full((440, 4096), 155, np.uint8)
    cv2.circle(frame, (322, 208), 20, 223, 5)
    cv2.circle(frame, (320, 210), 14, 45, -1)
    for x in range(332, 506):
        y = 210 + round(10 * np.sin((x - 332) / 58))
        cv2.line(frame, (x, y), (x, y + 3), int(75 + (x - 332) * .39), 1)
    result = _trace(255-frame if invert else frame, (306, 196, 334, 224), [], flow=True)
    assert result['bbox'] and 497 <= result['bbox'][2] < 535
    assert max(abs(y - 210) for x, y in result['tail']) < 24


def test_round_halo_alone_and_disconnected_streak_do_not_make_a_tail():
    frame = np.full((320, 440), 140, np.uint8)
    cv2.circle(frame, (160, 155), 23, 235, 5)
    cv2.circle(frame, (160, 155), 12, 55, -1)
    cv2.line(frame, (205, 155), (380, 155), 50, 2)
    assert _trace(frame, (148, 143, 172, 167), [], flow=True)['bbox'] is None


def test_equally_strong_opposite_necks_are_not_resolved_by_iteration_order():
    frame = np.full((300, 420), 160, np.uint8)
    cv2.line(frame, (110, 150), (310, 150), 70, 2)
    cv2.circle(frame, (210, 150), 10, 40, -1)
    assert _trace(frame, (200, 140, 220, 160), [], flow=True)['bbox'] is None


def test_wet_mount_tracks_turn_back_past_head():
    frame = np.full((500, 600), 160, np.uint8)
    cv2.ellipse(frame, (270, 178), (55, 57), 0, -90, 90, 70, 3, cv2.LINE_AA)
    cv2.line(frame, (270, 235), (177, 235), 143, 3, cv2.LINE_AA)
    result = _trace(frame, (255, 106, 285, 136), [], flow=False)
    assert result['bbox'] and result['bbox'][0] <= 185 and result['bbox'][2] >= 320


def test_folded_weak_continuation_stops_before_neighbor():
    frame = np.full((400, 600), 160, np.uint8)
    center = np.array([300., 160.])
    angles = np.linspace(-np.pi/2, np.pi/2, 40)
    path = np.column_stack((300 + 40*np.cos(angles), 200 + 40*np.sin(angles)))
    cv2.line(frame, (300, 240), (190, 240), 150, 3)
    trace = wet_tip(frame, path, center, [])
    assert trace[-1, 0] < 210
    guarded = wet_tip(frame, path, center, [np.array([240, 225, 265, 255])])
    assert guarded[-1, 0] > 265
    assert np.array_equal(wet_tip(np.full_like(frame, 160), path, center, []), path)


def test_flow_extension_does_not_cross_unlabelled_dark_particle():
    frame = np.full((160, 220), 165, np.uint8)
    cv2.line(frame, (85, 80), (190, 80), 148, 2)
    path = np.column_stack((np.arange(85., 190.), np.full(105, 80.)))
    center = np.array([70., 80.])
    assert len(flow_stop(frame, path, center, 1)) == len(path)
    cv2.circle(frame, (149, 80), 8, 40, -1)
    assert flow_stop(frame, path, center, 1)[-1, 0] < 145


def test_endpoint_uses_exact_source_frame_and_does_not_save(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_FILE', tmp_path / 'isolated.db')
    monkeypatch.setattr(main, 'TRACK_DATA_DIR', tmp_path / 'media')
    monkeypatch.setattr(main, 'LEGACY_TRACK_DATA_DIR', tmp_path / 'legacy')
    db.init_db()
    actor = db.create_user('proposal-user', 'unused')
    with db.connect() as connection:
        flow_store.migrate(connection)
    directory = main.TRACK_DATA_DIR / 'source'
    directory.mkdir(parents=True)
    source = directory / 'clip.avi'
    image, _ = frame_with_tail(229)
    writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*'MJPG'), 18, (420, 260))
    assert writer.isOpened()
    try:
        for frame in (np.full_like(image, 160), image):
            writer.write(cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR))
    finally:
        writer.release()
    state = directory / 'workspace_state.json'
    state.write_text(json.dumps({'bodyAnnotations': []}), encoding='utf-8')
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    headers = {'Authorization': 'Bearer ' + sign_jwt({'uid': actor})}
    client = TestClient(main.app)
    url = '/api/track/body-proposal/source'
    assert client.post(url, json={'frameIndex': 0, 'head': HEAD}).status_code == 401
    first = client.post(url, headers=headers, json={'frameIndex': 0, 'head': HEAD})
    assert first.status_code == 200 and first.json()['bbox'] is None
    second = client.post(url, headers=headers, json={'frameIndex': 1, 'head': HEAD})
    assert second.status_code == 200 and second.json()['bbox'] is not None, second.text
    assert client.post(url, headers=headers, json={'frameIndex': 2, 'head': HEAD}).status_code == 404
    assert client.post(url, headers=headers, json={'frameIndex': 1, 'head': (-1, *HEAD[1:])}).status_code == 422
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
    with db.connect() as connection:
        assert connection.execute('SELECT count(*) FROM flow_body_boxes').fetchone()[0] == 0
