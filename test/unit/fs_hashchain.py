import pytest

from amitools.fs.adfs_volume import ADFSVolume
from amitools.fs.blkdev.adf_block_device import ADFBlockDevice
from amitools.fs import dostype
from amitools.fs.filename import FileName
from amitools.fs.fs_string import FSString

# more names than the 72 hash slots, so chains must collide
NAMES = ["file%03d" % i for i in range(150)]


def _assert_sorted(volume, directory):
    for slot, head in enumerate(directory.block.hash_table):
        chain = []
        blk_num = head
        while blk_num:
            chain.append(blk_num)
            data = volume.blkdev.read_block(blk_num)
            blk_num = int.from_bytes(data[-16:-12], "big")
        assert chain == sorted(chain), "slot %d: %r" % (slot, chain)


def _names(directory):
    directory.ensure_entries()
    return sorted(e.name.get_unicode_name() for e in directory.get_entries())


@pytest.fixture(
    params=[
        dostype.DOS0,
        dostype.DOS1,
        dostype.DOS2,
        dostype.DOS3,
        dostype.DOS4,
        dostype.DOS5,
    ],
    ids=["ofs", "ffs", "ofs-intl", "intl", "ofs-dircache", "dircache"],
)
def volume(request, tmp_path):
    blkdev = ADFBlockDevice(str(tmp_path / "disk.adf"))
    blkdev.create()
    vol = ADFSVolume(blkdev)
    vol.create(FSString("Test"), dos_type=request.param)
    yield vol
    vol.close()
    blkdev.close()


def _reopen(volume):
    vol = ADFSVolume(volume.blkdev)
    vol.open()
    return vol


def fs_hashchain_create_keeps_chains_sorted_test(volume):
    root = volume.get_root_dir()
    for name in NAMES:
        root.create_file(FSString(name), b"x")
    vol = _reopen(volume)
    _assert_sorted(vol, vol.get_root_dir())
    assert _names(vol.get_root_dir()) == NAMES


def fs_hashchain_create_in_freed_block_keeps_chains_sorted_test(volume):
    root = volume.get_root_dir()
    for name in NAMES:
        root.create_file(FSString(name), b"x")
    for name in NAMES[::3]:
        volume.get_path_name(FSString(name)).delete()
    for name in NAMES[::3]:
        root.create_file(FSString("new" + name), b"x")
    vol = _reopen(volume)
    _assert_sorted(vol, vol.get_root_dir())


def fs_hashchain_new_directory_keeps_successor_test(volume):
    root = volume.get_root_dir()
    target_name = FSString("target")
    target_hash = FileName(target_name, is_intl=volume.is_intl).hash(
        hash_size=root.hash_size
    )
    name = next(
        "dir%03d" % i
        for i in range(1000)
        if FileName(FSString("dir%03d" % i), is_intl=volume.is_intl).hash(
            hash_size=root.hash_size
        )
        == target_hash
    )
    filler = root.create_file(FSString("filler"), b"x")
    target = root.create_file(target_name, b"x")
    filler.delete()
    directory = root.create_dir(FSString(name))
    assert directory.block.blk_num < target.block.blk_num

    reopened = _reopen(volume).get_root_dir()
    assert _names(reopened) == sorted([name, "target"])
    _assert_sorted(volume, reopened)


def fs_hashchain_rename_keeps_chains_sorted_test(volume):
    root = volume.get_root_dir()
    for name in NAMES:
        root.create_file(FSString(name), b"x")
    # move old blocks into chains that hold newer ones
    for name in NAMES[:50]:
        root.rename_node(volume.get_path_name(FSString(name)), FSString("r" + name))
    vol = _reopen(volume)
    _assert_sorted(vol, vol.get_root_dir())
    assert len(_names(vol.get_root_dir())) == len(NAMES)


def fs_hashchain_create_prev_write_failure_no_retry_test(volume, monkeypatch):
    root = volume.get_root_dir()
    for name in NAMES:
        root.create_file(FSString(name), b"x")
    root.ensure_entries()

    candidate = None
    prev = None
    for i in range(100):
        name = "new%03d" % i
        fn = FileName(FSString(name), is_intl=volume.is_intl, is_longname=volume.is_longname)
        if fn.is_valid():
            hash_key = fn.hash(hash_size=root.hash_size)
            chain = root.name_hash[hash_key]
            if len(chain) > 1:
                _, prev, _ = root._chain_slot(hash_key, 10000)
                if prev is not None:
                    candidate = name
                    break
    assert candidate is not None

    calls = []

    def failing_write():
        calls.append(prev.block.blk_num)
        raise IOError("predecessor write failed")

    with monkeypatch.context() as patch:
        patch.setattr(prev.block, "write", failing_write)
        with pytest.raises(IOError):
            root.create_file(FSString(candidate), b"x")
    assert len(calls) == 1

    vol = _reopen(volume)
    assert candidate not in _names(vol.get_root_dir())


def fs_hashchain_create_double_write_failure_recovers_directory_test(
    volume, monkeypatch
):
    root = volume.get_root_dir()
    for name in NAMES:
        root.create_file(FSString(name), b"x")
    root.ensure_entries()

    candidate = None
    prev = None
    for i in range(100):
        name = "recover%03d" % i
        fn = FileName(
            FSString(name),
            is_intl=volume.is_intl,
            is_longname=volume.is_longname,
        )
        if fn.is_valid():
            hash_key = fn.hash(hash_size=root.hash_size)
            chain = root.name_hash[hash_key]
            if len(chain) > 1:
                _, prev, _ = root._chain_slot(hash_key, 10000)
                if prev is not None:
                    candidate = name
                    break
    assert candidate is not None

    prev_calls = 0
    prev_write = prev.block.write

    def failing_prev_write():
        nonlocal prev_calls
        prev_calls += 1
        if prev_calls == 1:
            prev_write()
            return
        raise IOError("predecessor rollback write failed")

    def failing_directory_write():
        raise IOError("directory write failed")

    with monkeypatch.context() as patch:
        patch.setattr(prev.block, "write", failing_prev_write)
        patch.setattr(root.block, "write", failing_directory_write)
        with pytest.raises(IOError):
            root.create_file(FSString(candidate), b"x")

    assert candidate in _names(root)
    vol = _reopen(volume)
    assert candidate in _names(vol.get_root_dir())


def fs_hashchain_create_directory_write_failure_rolls_back_test(volume, monkeypatch):
    root = volume.get_root_dir()
    for name in NAMES:
        root.create_file(FSString(name), b"x")
    calls = []

    def failing_write(block):
        calls.append(block.blk_num)
        raise IOError("directory write failed")

    with monkeypatch.context() as patch:
        patch.setattr(type(root.block), "write", failing_write)
        with pytest.raises(IOError):
            root.create_file(FSString("new"), b"x")
    assert len(calls) == 1

    vol = _reopen(volume)
    assert "new" not in _names(vol.get_root_dir())
