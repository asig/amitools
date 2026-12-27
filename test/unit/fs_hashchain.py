import pytest

from amitools.fs.adfs_volume import ADFSVolume
from amitools.fs.blkdev.adf_block_device import ADFBlockDevice
from amitools.fs import dostype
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
