import hashlib
import json
import tarfile
import pytest
from tools.prepare_sync import prepare


def layout(tmp_path):
    source, target = tmp_path/'source', tmp_path/'target'
    for root in (source, target):
        (root/'remote_platform').mkdir(parents=True)
        (root/'remote_platform/projects.py').write_text('old')
    (source/'integration').mkdir()
    (source/'integration/source-map.json').write_text(json.dumps({'format':1,'files':{
        'remote_platform/projects.py':{'platform_path':'remote_platform/projects.py',
                                      'baseline_sha256':hashlib.sha256(b'old').hexdigest()}}}))
    return source,target


def test_prepares_only_changes_without_target_write(tmp_path):
    source,target=layout(tmp_path)
    (source/'remote_platform/projects.py').write_text('new')
    result=prepare(source,target,tmp_path/'out')
    assert len(result['changes'])==1 and not result['target_modified'] and not result['deployed']
    assert (target/'remote_platform/projects.py').read_text()=='old'
    with tarfile.open(tmp_path/'out/candidate.tar.gz') as archive:
        assert archive.getnames()==['remote_platform/projects.py']
        assert archive.extractfile(archive.getmembers()[0]).read()==b'new'


def test_conflict_fails_before_writing_candidate(tmp_path):
    source,target=layout(tmp_path)
    (source/'remote_platform/projects.py').write_text('friend')
    (target/'remote_platform/projects.py').write_text('owner')
    with pytest.raises(ValueError,match='merge manually'):prepare(source,target,tmp_path/'out')
    assert not (tmp_path/'out').exists()
    assert (target/'remote_platform/projects.py').read_text()=='owner'


def test_new_file_requires_mapping_and_symlinks_refused(tmp_path):
    source,target=layout(tmp_path)
    (source/'remote_platform/new.py').write_text('new')
    with pytest.raises(ValueError,match='needs mapping'):prepare(source,target,tmp_path/'out')
    (source/'remote_platform/new.py').unlink()
    path=source/'remote_platform/projects.py';path.unlink();path.symlink_to(target/'remote_platform/projects.py')
    with pytest.raises(ValueError,match='Symlink'):prepare(source,target,tmp_path/'out')


def test_already_synced_noop_and_target_output_rejected(tmp_path):
    source,target=layout(tmp_path)
    assert prepare(source,target,tmp_path/'out')['changes']==[]
    with pytest.raises(ValueError,match='inside the target'):prepare(source,target,target/'out')
