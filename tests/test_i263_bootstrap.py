import importlib.util
from pathlib import Path
import pytest
p=Path('scripts/i263_bootstrap.py')
spec=importlib.util.spec_from_file_location('ibd_bootstrap',p)
module=importlib.util.module_from_spec(spec)
if p.exists(): spec.loader.exec_module(module)

def test_rejects_duplicate_volume_before_preparation():
    names={name:'lab-'+name for name in ('panel','identity','ingestion','inbox','custody','receipts','receiver','machine-secret','backups','identity-backups')}
    names['panel']=names['identity']
    with pytest.raises(ValueError): module.validate_volumes(names,'lab-')

def test_accepts_only_expected_exclusive_names():
    names={name:'lab-'+name for name in ('panel','identity','ingestion','inbox','custody','receipts','receiver','machine-secret','backups','identity-backups')}
    module.validate_volumes(names,'lab-')
    names['panel']='legacy-panel'
    with pytest.raises(ValueError): module.validate_volumes(names,'lab-')


def test_volume_metadata_rejects_nonlocal_and_unlabeled():
    valid={'Name':'lab-panel','Driver':'local','Labels':{'ibd.installation':'lab','ibd.component':'panel'},'Options':{}}
    module.validate_volume_metadata(valid,'lab-panel','lab','panel')
    for key,value in [('Driver','remote'),('Labels',{}),('Options',{'device':'/tmp'})]:
        bad=dict(valid);bad[key]=value
        with pytest.raises(ValueError): module.validate_volume_metadata(bad,'lab-panel','lab','panel')

def test_reference_from_stopped_container_must_be_rejected():
    assert module.volume_has_references([{'Mounts':[{'Type':'volume','Name':'lab-panel'}],'State':{'Running':False}}],{'lab-panel'})
