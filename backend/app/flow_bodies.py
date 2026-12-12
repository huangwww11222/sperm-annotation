"""Manual whole-body geometry anchored to positive microfluidic head labels."""
import json
import math
from contextlib import closing

from . import flow_recheck, flow_store as store
from .db import connect
from .review_workflow import ReviewError, now, packed


def centered_box(x: float, y: float, w: float, h: float, width: int, height: int) -> list[float] | None:
    box = [max(0.0, x - w / 2), max(0.0, y - h / 2), min(float(width), x + w / 2), min(float(height), y + h / 2)]
    return box if box[2] - box[0] >= 2 and box[3] - box[1] >= 2 else None


def doubtful(item: dict, dropped: list[int], frame: int) -> bool:
    if not dropped:
        return False
    if frame in item['shown']:
        return frame in dropped
    below, above = [f for f in item['shown'] if f < frame], [f for f in item['shown'] if f > frame]
    return bool((below and below[-1] in dropped) or (above and above[0] in dropped))


def head_box(record, item, answer, frame, row):
    if answer and answer['answer'] == 'yes' and not doubtful(item, answer['dropped'], frame):
        box = centered_box(*row[1:], record['width'], record['height'])
        if box:
            return [round(value, 2) for value in box]
    return None


def anchors(record, answers, scanned=False):
    for item in record['targets']:
        answer = answers.get(item['id'])
        for row in item['frames']:
            frame = row[0]
            if scanned and frame == record['scanFrame']:
                continue
            head = head_box(record, item, answer, frame, row)
            if head:
                yield (item['id'], frame), head


def valid(box, head, record):
    return (isinstance(box, list) and len(box) == 4
            and all(type(v) in (int, float) and math.isfinite(v) for v in box)
            and 0 <= box[0] <= head[0] < head[2] <= box[2] <= record['width']
            and 0 <= box[1] <= head[1] < head[3] <= box[3] <= record['height'])


def saved(c, media_id, run_id):
    return {(row['target_key'], row['frame_index']): json.loads(row['bbox_json'])
            for row in c.execute('SELECT * FROM flow_body_boxes WHERE media_id=? AND run_id=?',
                                 (media_id, run_id))}


def entries(boxes):
    return [{'targetId': key, 'frameIndex': frame, 'bbox': box} for (key, frame), box in sorted(boxes.items())]


def put(c, media_id, run_id, key, frame, box, actor):
    if box is None:
        c.execute('DELETE FROM flow_body_boxes WHERE media_id=? AND run_id=? AND target_key=? AND frame_index=?',
                  (media_id, run_id, key, frame))
        return
    c.execute('''INSERT INTO flow_body_boxes VALUES (?,?,?,?,?,?,?)
                 ON CONFLICT(media_id,run_id,target_key,frame_index) DO UPDATE
                 SET bbox_json=excluded.bbox_json, actor_id=excluded.actor_id, updated_at=excluded.updated_at''',
              (media_id, run_id, key, frame, packed(box), actor, now()))


def source(c, media_id, run_id=None):
    _, run = store._run(c, media_id, run_id)
    if store._progress(c, media_id, run)['state'] != 'done':
        raise ReviewError('FLOW_NOT_DONE', '请先完成这段视频的判定')
    run_id = run['run_id']
    record = store.record_of(media_id, run_id)
    answers = flow_recheck.final_answers(c, media_id, run_id)
    scanned = c.execute('SELECT 1 FROM flow_scans WHERE media_id=? AND run_id=?', (media_id, run_id)).fetchone() is not None
    return record, answers, scanned


def detail(media_id):
    with closing(connect()) as c:
        c.execute('BEGIN')
        record, answers, scanned = source(c, media_id)
        boxes = saved(c, media_id, record['runId'])
        queue = [{'targetId': key, 'frameIndex': frame, 'head': head, 'bbox': boxes.get((key, frame))}
                 for (key, frame), head in anchors(record, answers, scanned)]
        queue.sort(key=lambda item: (item['frameIndex'], item['targetId']))
        return {'runId': record['runId'], 'width': record['width'], 'height': record['height'],
                'frameCount': record['frameCount'], 'scanFrame': record['scanFrame'] if scanned else None,
                'items': queue}


def save(media_id, run_id, key, frame, box, previous, actor):
    with closing(connect()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        record, answers, scanned = source(c, media_id, run_id)
        item = next((item for item in record['targets'] if item['id'] == key), None)
        row = next((row for row in item['frames'] if row[0] == frame), None) if item else None
        head = head_box(record, item, answers.get(key), frame, row) if row and not (scanned and frame == record['scanFrame']) else None
        if head is None or (box is not None and not valid(box, head, record)):
            raise ReviewError('INVALID_FLOW_BODY', '全身框须覆盖同帧已确认精子的完整头框，并在影像范围内', 422)
        existing = c.execute('SELECT bbox_json FROM flow_body_boxes WHERE media_id=? AND run_id=? AND target_key=? AND frame_index=?',
                             (media_id, run_id, key, frame)).fetchone()
        current = json.loads(existing['bbox_json']) if existing else None
        if current != box:
            if current != previous:
                raise ReviewError('FLOW_BODY_CONFLICT', '全身框已被其他人修改，请重新打开')
            put(c, media_id, run_id, key, frame, box, actor)
        return {'bbox': box}
