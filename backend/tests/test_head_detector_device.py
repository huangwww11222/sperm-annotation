"""Exercise every detector entry point with the deployment's device setting.

Only the model is faked; crops, batching, device forwarding and lock recovery
run through the production detector. Compose rendering needs separate validation.
"""
from pathlib import Path
from types import SimpleNamespace
import re

import numpy as np
import pytest
import yaml

from app import head_click

ROOT = Path(__file__).resolve().parents[2]


class Values:
    def __init__(self, value):
        self.value = value

    def cpu(self):
        return self

    def tolist(self):
        return self.value


def deployment_device(mode, override):
    # Check the actual Compose environment mappings without requiring a daemon.
    env = yaml.safe_load((ROOT / 'compose.yaml').read_text(encoding='utf-8'))['services']['backend']['environment']
    if mode == 'gpu':
        env.update(yaml.safe_load((ROOT / 'compose.gpu.yaml').read_text(encoding='utf-8'))['services']['backend']['environment'])
    value = env.get('HEAD_DETECTOR_DEVICE')
    if value is not None:
        value = re.sub(r'\$\{HEAD_DETECTOR_DEVICE:-([^}]+)\}', lambda m: override or m[1], value)
    return value


@pytest.mark.parametrize('mode,override,expected', [
    ('gpu', None, 'cuda:0'),
    ('gpu', '', 'cuda:0'),
    ('gpu', 'cpu', 'cpu'),
    ('gpu', 'cuda:1', 'cuda:1'),
    ('cpu', None, 'cpu'),
])
@pytest.mark.parametrize('operation', ['propose', 'detect_edges', 'detect_frame', 'detect_regions'])
def test_deployment_device_reaches_all_predictions_and_failure_recovers(
        tmp_path, monkeypatch, mode, override, expected, operation):
    configured = deployment_device(mode, override)
    monkeypatch.delenv('HEAD_DETECTOR_DEVICE', raising=False)
    if configured is not None:
        monkeypatch.setenv('HEAD_DETECTOR_DEVICE', configured)
    path = tmp_path / 'head.pt'
    path.write_bytes(b'fake weight for device forwarding test')
    monkeypatch.setenv('HEAD_DETECTOR_MODEL', str(path))
    calls = []
    failing = False

    def predict(images, **kwargs):
        calls.append(kwargs['device'])
        if failing:
            raise RuntimeError('injected device failure')
        count = len(images) if isinstance(images, list) else 1
        return [SimpleNamespace(boxes=SimpleNamespace(
            xyxy=Values([[20, 20, 30, 30]]), conf=Values([.9]))) for _ in range(count)]

    monkeypatch.setattr(head_click, '_model', SimpleNamespace(predict=predict))
    monkeypatch.setattr(head_click, '_model_path', str(path.resolve()))
    image = np.zeros((600, 800, 3), dtype=np.uint8)

    def invoke():
        if operation == 'propose':
            return head_click.propose(image, 25, 25)
        if operation == 'detect_regions':
            return head_click.detect_regions(image, [[20, 20, 30, 30], [700, 500, 710, 510]])
        return getattr(head_click, operation)(image)

    assert invoke()
    assert calls and set(calls) == {expected}
    calls.clear()
    failing = True
    with pytest.raises(RuntimeError, match='injected device failure'):
        invoke()
    assert calls == [expected]  # No silent retry on CPU after a GPU failure.
    failing = False
    assert invoke()  # Failed predictions release the shared detector lock.
