"""Rescreen unstarted microfluidic videos, keeping the published round until commit."""
import json
import logging
import os
import shutil
from contextlib import closing
from pathlib import Path

from . import flow_store as store, flow_targets
from .db import connect
from .review_workflow import ReviewError, packed

log = logging.getLogger('review.flow')
STAGING = '.rescreen-staging'


def check(c, media_id, expected_run):
    media, run = store._run(c, media_id, expected_run)
    if media['imported_json'] is not None or store._answered(c, media_id):
        raise ReviewError('FLOW_HAS_ANSWERS', '已有查漏、挑选或判定，已跳过')
    for table in ('flow_rechecks', 'flow_body_boxes'):
        if c.execute(f'SELECT 1 FROM {table} WHERE media_id=? LIMIT 1', (media_id,)).fetchone():
            raise ReviewError('FLOW_HAS_ANSWERS', '已有复查或全身框，已跳过')
    info = json.loads(run['info_json'])
    if info.get('wallThreshold') == flow_targets.CANDIDATE_MIN_SCORE:
        raise ReviewError('FLOW_ALREADY_SCREENED', '已按 0.5 重筛')
    return info


def detect_candidates(images):
    """Keep the inclusive threshold even when inference uses a strict score cutoff."""
    from .head_click import detect_batch
    threshold = flow_targets.CANDIDATE_MIN_SCORE
    return [[box for box in boxes if box[4] >= threshold]
            for boxes in detect_batch(images, conf=threshold - 1e-6, caller='flow')]


def recover(directory: Path):
    """The DB commit selects the winning directory even if both rounds have the same run ID."""
    stage = directory / STAGING
    if stage.is_symlink() or not (stage / 'task').is_file():
        return
    previous = stage / 'previous'
    live = directory / flow_targets.DIRECTORY
    if previous.exists():
        with closing(connect()) as c:
            _, run = store._run(c, directory.name)
            committed = json.loads(run['info_json']).get('rescreenId') == (stage / 'task').read_text()
        if not committed:
            if live.exists():
                os.replace(live, stage / 'discard')
            os.replace(previous, live)
        else:
            os.replace(previous, stage / 'discard')
    shutil.rmtree(stage)


def run(task_id, media_id, expected_run, directory, video, info, sha256, report):
    with closing(connect()) as c:
        check(c, media_id, expected_run)
    recover(directory)
    stage = directory / STAGING
    record = flow_targets.read_record(directory)
    cached = bool(record and record.get('runId') == expected_run and record.get('sha256') == sha256
                  and record.get('detector') == 'ok' and record.get('frameCount') == info['frameCount']
                  and isinstance(record.get('targets'), list)
                  and all(type(t.get('score')) in (int, float) and 0 <= t['score'] <= 1 for t in record['targets']))
    try:
        if not cached:
            stage.mkdir()
            (stage / 'task').write_text(task_id)
            record = flow_targets.find(stage, video, info, sha256, detect_candidates, progress=report)
            if record.get('detector') != 'ok':
                raise ReviewError('FLOW_DETECTOR_FAILED', '检测器不可用，已保留原候选，请重试')
        with closing(connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            check(c, media_id, expected_run)
            store.publish_in_transaction(c, media_id, record, rescreen=True)
            _, new_run = store._run(c, media_id, record['runId'])
            meta = json.loads(new_run['info_json'])
            meta.update(wallThreshold=flow_targets.CANDIDATE_MIN_SCORE, rescreenId=task_id, reusedScores=cached)
            c.execute('UPDATE flow_runs SET info_json=? WHERE media_id=? AND run_id=?',
                      (packed(meta), media_id, record['runId']))
            if not cached:
                os.replace(directory / flow_targets.DIRECTORY, stage / 'previous')
                os.replace(stage / flow_targets.DIRECTORY, directory / flow_targets.DIRECTORY)
        with store._records_lock:
            store._records.pop((media_id, expected_run), None)
            store._records.pop((media_id, record['runId']), None)
        log.info('flow.rescreened media=%s previous=%s run=%s task=%s', media_id, expected_run, record['runId'], task_id)
        return record
    finally:
        recover(directory)
