import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from runtime import profiling, warm_pages


def test_snapprofile_source_is_pinned_and_unmodified():
    source = Path(__file__).resolve().parents[1] / 'runtime/vendor/snapprofile.py'
    assert hashlib.sha256(source.read_bytes()).hexdigest() == (
        'b4e50b47036beddc1e9a6bb181273022b7e0f333d396bd77e1363ff94e928aea')


def test_profiling_disabled_does_not_load_library_or_change_callable(monkeypatch):
    monkeypatch.setenv('SNAPPROFILE', '0')
    monkeypatch.setattr(profiling, '_profiler', None)
    monkeypatch.setitem(sys.modules, 'runtime.vendor.snapprofile', None)
    function = lambda: 'ok'
    assert profiling.start() is None
    assert profiling.invocation(function) is function


def test_profiling_starts_once_and_delegates_to_vendored_library(monkeypatch):
    monkeypatch.setenv('SNAPPROFILE', '1')
    monkeypatch.setattr(profiling, '_profiler', None)
    fake = SimpleNamespace(start=Mock(), invocation=Mock(side_effect=lambda function: function))
    monkeypatch.setitem(sys.modules, 'runtime.vendor.snapprofile', fake)
    import runtime.vendor
    monkeypatch.setattr(runtime.vendor, 'snapprofile', fake, raising=False)
    function = lambda: 'ok'
    assert profiling.invocation(function) is function
    assert profiling.start() is fake
    fake.start.assert_called_once()
    fake.invocation.assert_called_once_with(function)


def root_owned_files(monkeypatch):
    original = warm_pages.os.fstat

    def fstat(fd):
        info = original(fd)
        return SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size, st_uid=0)

    monkeypatch.setattr(warm_pages.os, 'fstat', fstat)


def test_warm_pages_are_bounded_deduplicated_and_closed(tmp_path, monkeypatch):
    root_owned_files(monkeypatch)
    small = tmp_path / 'small.pyc'
    small.write_bytes(b'x' * 4096)
    large = tmp_path / 'large.pyc'
    large.write_bytes(b'x' * 16384)
    warm = warm_pages.WarmPages([tmp_path], budget_bytes=8192)
    report = warm.retain([str(small), str(large), str(small)])
    assert report == {'files': 1, 'bytes': 4096, 'budget_bytes': 8192}
    mapping = warm.mappings[0]
    assert mapping[:4] == b'xxxx'
    warm.close()
    assert mapping.closed
    assert warm.bytes == 0 and not warm.files


def test_warm_pages_refuse_outside_paths_links_and_writable_files(tmp_path, monkeypatch):
    root_owned_files(monkeypatch)
    trusted = tmp_path / 'image'
    trusted.mkdir()
    private = tmp_path / 'tenant-secret'
    private.write_text('never preload this')
    (trusted / 'escape').symlink_to(private)
    writable = trusted / 'writable'
    writable.write_text('not immutable')
    writable.chmod(0o666)
    warm = warm_pages.WarmPages([trusted])
    assert warm.retain([str(private), str(trusted / 'escape'), str(writable),
                        'relative.py', str(trusted / '../tenant-secret')])['files'] == 0
    warm.close()


def test_warm_pages_prefer_bytecode_without_double_counting(tmp_path, monkeypatch):
    import importlib.util
    root_owned_files(monkeypatch)
    source = tmp_path / 'module.py'
    source.write_text('value = 1')
    bytecode = Path(importlib.util.cache_from_source(str(source)))
    bytecode.parent.mkdir()
    bytecode.write_bytes(b'compiled-for-test')
    warm = warm_pages.WarmPages([tmp_path])
    result = warm.retain([str(source), str(bytecode)])
    assert result['files'] == 1
    assert warm.files == {bytecode}
    warm.close()


@pytest.mark.parametrize('budget', [-1, 129 * 1024 * 1024])
def test_warm_page_budget_is_validated(tmp_path, budget):
    with pytest.raises(ValueError):
        warm_pages.WarmPages([tmp_path], budget_bytes=budget)
