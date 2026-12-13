"""Synthetic original frames exercise suggestions and their read-only API."""
import json

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pytest

from app import db, flow_store, main
from app.auth import sign_jwt
from app.services.body_proposal import _trace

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
