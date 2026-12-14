import copy
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('collector',ROOT/'smart_noc_collect.py')
c=importlib.util.module_from_spec(spec); spec.loader.exec_module(c)


def sas():
    # Synthetic SAS fixture using smartctl 7.3 fields after a successful long test.
    return {'smartctl':{'version':[7,3],'exit_status':0,'output':['Non-medium error count:        0']},
            'device':{'name':'/dev/bus/0','type':'megaraid,0','protocol':'SCSI'},
            'scsi_vendor':'HGST','scsi_product':'HUC101860CSS200','scsi_model_name':'HGST HUC101860CSS200',
            'scsi_revision':'FU39','serial_number':'SAS_FIXTURE_001','rotation_rate':10000,
            'smart_status':{'passed':True},'temperature':{'current':42,'drive_trip':50},
            'power_on_time':{'hours':52718,'minutes':1},'scsi_grown_defect_list':0,
            'scsi_error_counter_log':{op:{'total_uncorrected_errors':0,'total_errors_corrected':v}
                                      for op,v in [('read',13890),('write',0),('verify',28642)]},
            'scsi_self_test_0':{'code':{'value':2,'string':'Background long'},
                                'result':{'value':0,'string':'Completed'},
                                'failed_segment':{'value':96},'power_on_time':{'hours':52715}}}


def nvme():
    return {'smartctl':{'exit_status':0},'device':{'protocol':'NVMe'},
            'model_name':'NVMe fixture','serial_number':'NVME1','smart_status':{'passed':True},
            'nvme_smart_health_information_log':{'temperature':37,'power_on_hours':2100,
                'critical_warning':0,'media_errors':0,'percentage_used':7,
                'available_spare':100,'available_spare_threshold':10},
            'nvme_self_test_log':{'table':[{'self_test_result':{'value':0,'string':'Completed without error'},
                'self_test_code':{'value':2},'power_on_hours':2000}]}}


DEV=c.descriptor({'name':'/dev/bus/0','type':'megaraid,0'})


class Normalization(unittest.TestCase):
    def test_hgst_health_and_long_test(self):
        s=c.normalize(sas(),0,DEV,1000)
        self.assertEqual(s['model_name'],'HGST HUC101860CSS200')
        self.assertEqual(s['serial_number'],'SAS_FIXTURE_001')
        self.assertEqual((s['health_passed'],s['self_test_passed'],s['self_test_state']),(1,'true',0))
        self.assertEqual(s['long_test_age_hours'],3)
        self.assertEqual(s['sas_read_uncorrected'],0)
        self.assertEqual(s['non_medium_errors'],0)
        self.assertEqual(s['temperature_trip'],50)
        self.assertNotIn('percentage_used',s)
        self.assertNotIn('media_errors',s)
        self.assertEqual(s['attributes'],{})

    def test_missing_is_not_zero(self):
        r=sas();r.pop('temperature');r.pop('scsi_grown_defect_list');r['smartctl'].pop('output')
        s=c.normalize(r,0,DEV,1000)
        for f in ['temperature','temperature_trip','grown_defects','non_medium_errors']:
            self.assertNotIn(f,s)

    def test_model_vendor_product_fallback(self):
        r=sas();r.pop('scsi_model_name')
        self.assertEqual(c.normalize(r,0,DEV,1000)['model_name'],'HGST HUC101860CSS200')

    def test_command_failure_does_not_fabricate_good_health(self):
        r=sas();r['smartctl']['exit_status']=2
        s=c.normalize(r,2,DEV,1000)
        self.assertEqual(s['collection_ok'],0)
        self.assertEqual(s['exit_status'],2)
        self.assertNotIn('health_passed',s)
        self.assertNotIn('sample_epoch',s)

    def test_timeout_preserves_unknown_exit_status(self):
        s=c.normalize(None,None,DEV,1000,'timeout')
        self.assertEqual(s['collection_ok'],0)
        self.assertNotIn('exit_status',s)
        self.assertNotIn('self_test_passed',s)
        self.assertNotIn('sample_epoch',s)

    def test_timeout_in_subprocess_is_not_smart_exit_code(self):
        with patch.object(c.subprocess,'run',side_effect=subprocess.TimeoutExpired(['smartctl'],15)):
            raw,rc,error=c.run_json(['smartctl','-a','/dev/sda'],15)
        self.assertIsNone(raw)
        self.assertIsNone(rc)
        self.assertIn('timed out',error)

    def test_uint64_limit_never_wraps_to_zero(self):
        r=sas();r['scsi_grown_defect_list']=1<<64
        self.assertNotIn('grown_defects',c.normalize(r,0,DEV,1000))

    def test_valid_failing_health_is_still_collected(self):
        r=sas();r['smartctl']['exit_status']=8;r['smart_status']['passed']=False
        s=c.normalize(r,8,DEV,1000)
        self.assertEqual((s['collection_ok'],s['health_passed'],s['exit_status']),(1,0,8))

    def test_persistent_command_bit_sequence(self):
        actual=[]
        for code in (0,4,4,12,4,0):
            r=sas();r['smartctl']['exit_status']=code
            actual.append(c.normalize(r,code,DEV,1000)['exit_status'] & 4 == 4)
        self.assertEqual(actual,[False,True,True,True,True,False])

    def test_sas_selftest_fail_recover_interrupt_unknown(self):
        for code,wanted in [(0,'true'),(1,'interrupted'),(2,'interrupted'),(3,'false'),(7,'false'),(8,'unknown'),(15,'in_progress')]:
            with self.subTest(code=code):
                r=sas();r['scsi_self_test_0']['result']['value']=code
                self.assertEqual(c.normalize(r,0,DEV,1000)['self_test_passed'],wanted)

    def test_no_autotest_is_not_passed(self):
        r=sas();r.pop('scsi_self_test_0')
        s=c.normalize(r,0,DEV,1000)
        self.assertNotIn('self_test_passed',s)
        self.assertNotIn('long_test_age_hours',s)

    def test_ata_attributes_and_test(self):
        r={'smartctl':{'exit_status':0},'device':{'protocol':'ATA'},'model_name':'ATA fixture',
           'serial_number':'ATA1','rotation_rate':7200,'smart_status':{'passed':True},
           'ata_smart_attributes':{'table':[{'id':197,'name':'Current_Pending_Sector','raw':{'value':2}},
             {'id':198,'name':'Offline_Uncorrectable','raw':{'value':0}}]},
           'ata_smart_self_test_log':{'standard':{'table':[{'status':{'value':112,'string':'Completed: read failure'},'type':{'value':2},'lifetime_hours':100}]}},
           'power_on_time':{'hours':102}}
        s=c.normalize(r,0,DEV,1000)
        self.assertEqual(s['attributes']['current_pending_sector'],2)
        self.assertEqual(s['self_test_passed'],'false')
        self.assertIn('attr_current_pending_sector',c.features(s))
        self.assertNotIn('grown_defects',s)

    def test_nvme_fields_and_failure(self):
        r=nvme();s=c.normalize(r,0,DEV,1000)
        self.assertEqual(s['percentage_used'],7)
        self.assertIn('spare_pair',c.features(s))
        self.assertEqual(s['long_test_age_hours'],100)
        r['nvme_self_test_log']['table'][0]['self_test_result']['value']=8
        self.assertEqual(c.normalize(r,0,DEV,1000)['self_test_passed'],'false')
        r['nvme_self_test_log']['table'][0]['self_test_result']['value']=2
        self.assertEqual(c.normalize(r,0,DEV,1000)['self_test_passed'],'interrupted')

    def test_descriptor_validation(self):
        for path in ['/etc/passwd','/dev/../../etc/passwd','/dev/sda;touch /tmp/owned','/dev/sda\n']:
            with self.subTest(path=path),self.assertRaises(ValueError):
                c.descriptor({'name':path,'type':'scsi'})
        with self.assertRaises(ValueError):c.descriptor({'name':'/dev/sda','type':'-t long'})

    def test_json_atomic_and_limit(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'data.json';c.atomic_json(p,{'good':1})
            self.assertEqual(stat.S_IMODE(p.stat().st_mode),0o640)
            with self.assertRaises(ValueError):c.atomic_json(p,{'huge':'x'*60001})
            self.assertEqual(json.loads(p.read_text()),{'good':1})

    def test_persistent_device_alias_and_partition_filter(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t); target=p/'sda';target.touch();aliases=p/'by-id';aliases.mkdir()
            (aliases/'ata-drive').symlink_to(target)
            (aliases/'wwn-0x123').symlink_to(target)
            (aliases/'wwn-0x123-part1').symlink_to(target)
            self.assertEqual(c.canonical_path(str(target),aliases),str(aliases/'wwn-0x123'))

    def test_trip_without_current_temperature_is_not_published(self):
        r=sas();r['temperature'].pop('current')
        s=c.normalize(r,0,DEV,1000)
        self.assertNotIn('temperature_trip',s)
        self.assertNotIn('thermal_pair',c.features(s))


class DisplayNames(unittest.TestCase):
    def test_native_alias_is_readable_without_changing_identity(self):
        dev=c.descriptor({'name':'/dev/disk/by-id/wwn-fixture','type':'scsi'})
        before=copy.deepcopy(dev)
        with patch.object(c.Path,'resolve',return_value=Path('/dev/sda')):
            self.assertEqual(c.display_name(dev),'/dev/sda')
        self.assertEqual(dev,before)
        self.assertEqual(c.descriptor({'name':dev['path'],'type':dev['type']})['id'],dev['id'])

    def test_missing_alias_preserves_the_real_address(self):
        dev=c.descriptor({'name':'/dev/disk/by-id/wwn-fixture','type':'sat'})
        with patch.object(c.Path,'resolve',side_effect=FileNotFoundError):
            self.assertEqual(c.display_name(dev),dev['path'])

    def test_alias_outside_dev_is_not_used_as_a_disk_name(self):
        dev=c.descriptor({'name':'/dev/disk/by-id/wwn-fixture','type':'scsi'})
        with patch.object(c.Path,'resolve',return_value=Path('/etc/passwd')):
            self.assertEqual(c.display_name(dev),dev['path'])

    def test_explicit_raid_device_retains_passthrough_type(self):
        dev=c.descriptor({'name':'/dev/sdc','type':'megaraid,1'})
        with patch.object(c.Path,'resolve',return_value=Path('/dev/sdc')):
            self.assertEqual(c.display_name(dev),'megaraid,1 /dev/sdc')

    def test_bus_with_one_gateway_displays_the_confirmed_block_path(self):
        for dtype in ('megaraid,1','sat+megaraid,4'):
            with self.subTest(dtype=dtype):
                dev=c.descriptor({'name':'/dev/bus/0','type':dtype})
                before=copy.deepcopy(dev)
                with patch.object(c,'megaraid_gateways',return_value=['/dev/sdc']):
                    self.assertEqual(c.display_name(dev),dtype+' /dev/sdc')
                self.assertEqual(dev,before)

    def test_multiple_gateways_do_not_assign_a_disk_to_one_volume(self):
        dev=c.descriptor({'name':'/dev/bus/0','type':'megaraid,1'})
        with patch.object(c,'megaraid_gateways',return_value=['/dev/sda','/dev/sdc']):
            self.assertEqual(c.display_name(dev),'megaraid,1 /dev/bus/0 (via /dev/sda, /dev/sdc)')

    def test_sysfs_mapping_uses_the_exact_scsi_host_and_whole_disks(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);blocks=p/'block';blocks.mkdir()
            for name,host in [('sda','host1'),('sdb','host10'),('sda1','host1')]:
                device=p/'devices'/host/'target'/name;device.mkdir(parents=True)
                block=blocks/name;block.mkdir();(block/'device').symlink_to(device)
            (blocks/'sdc').mkdir()  # absent device metadata is ignored
            self.assertEqual(c.megaraid_gateways('1',blocks),['/dev/sda'])
            self.assertEqual(c.megaraid_gateways('10',blocks),['/dev/sdb'])

    def test_many_gateways_keep_trigger_names_short(self):
        dev=c.descriptor({'name':'/dev/bus/0','type':'megaraid,1'})
        with patch.object(c,'megaraid_gateways',return_value=['/dev/sd'+letter for letter in 'abcdefgh']):
            name=c.display_name(dev)
        self.assertEqual(name,'megaraid,1 /dev/bus/0 (via /dev/sda, /dev/sdb, /dev/sdc; +5 caminhos)')
        self.assertLess(len('NOC disco ['+name+']: Falha na coleta SMART'),255)

    def test_no_sysfs_mapping_keeps_the_passthrough_address(self):
        dev=c.descriptor({'name':'/dev/bus/0','type':'megaraid,1'})
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(c.megaraid_gateways('0',Path(tmp)/'missing'),[])
        with patch.object(c,'megaraid_gateways',return_value=[]):
            self.assertEqual(c.display_name(dev),'megaraid,1 /dev/bus/0')


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.p=Path(self.tmp.name)
        self.fix=self.p/'fixture.json';self.log=self.p/'calls.jsonl'
        self.fake=self.p/'smartctl'
        self.fake.write_text('#!'+sys.executable+'\n'+'''import os,sys,json,getopt
from pathlib import Path
a=sys.argv[1:]
with open(os.environ['SMART_NOC_CALL_LOG'],'a') as f:f.write(json.dumps(a)+'\\n')
# Validate the CLI too: a short -j takes no value in smartctl 7.3.
try:
    options, paths = getopt.gnu_getopt(a, 'ajd:', ['scan-open', 'json='])
except getopt.GetoptError as exc:
    print(json.dumps({'smartctl': {'exit_status': 1, 'messages': [{'string': str(exc)}]}}))
    sys.exit(1)
d=json.loads(Path(os.environ['SMART_NOC_FIXTURE']).read_text())
if '--scan-open' in a: response=d['scan']
else: response=d['query'].get(a[a.index('-d')+1]+'|'+a[-1],{'data':{'smartctl':{'exit_status':2,'messages':[{'string':'Device unavailable'}]}},'exit':2})
if 'stdout' in response:print(response['stdout'])
else:print(json.dumps(response['data']))
sys.exit(response.get('exit',0))
''')
        self.fake.chmod(0o755)
        self.fixture={'scan':{'data':{'devices':[{'name':'/dev/bus/0','type':'megaraid,0'}]}},
                      'query':{'megaraid,0|/dev/bus/0':{'data':sas(),'exit':0}}}

    def tearDown(self):self.tmp.cleanup()

    def run_collect(self,rescan=True):
        self.fix.write_text(json.dumps(self.fixture))
        env={**os.environ,'SMART_NOC_FIXTURE':str(self.fix),'SMART_NOC_CALL_LOG':str(self.log)}
        p=subprocess.run([sys.executable,str(ROOT/'smart_noc_collect.py'),'--smartctl',str(self.fake),
              '--cache-dir',str(self.p/'cache'),'--state-dir',str(self.p/'state'),'--timeout','2']+(['--rescan'] if rescan else []),
              capture_output=True,text=True,env=env,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        return json.loads((self.p/'cache'/(DEV['id']+'.json')).read_text())

    def status(self):return json.loads((self.p/'cache'/'status.json').read_text())

    def test_real_subprocess_cache_and_read_only_arguments(self):
        s=self.run_collect()
        self.assertEqual(s['health_passed'],1)
        d=json.loads((self.p/'cache'/'discovery.json').read_text())
        self.assertEqual(d[0]['{#NAME}'],'bus/0 megaraid,0')
        self.assertTrue(d[0]['{#DISPLAYNAME}'].startswith('megaraid,0 /dev/'))
        self.assertIn('grown_defects',d[0]['{#FEATURES}'])
        for line in self.log.read_text().splitlines():
            args=json.loads(line)
            self.assertTrue('--scan-open' in args or ('-a' in args and '--json=o' in args))
            self.assertFalse(any(a in ('-t','-s','--set','--test','-X') for a in args))

    def test_discovery_failure_keeps_known_failed_disk(self):
        self.run_collect()
        self.fixture['scan']={'data':{'devices':[]}}
        self.fixture['query']={}
        s=self.run_collect()
        self.assertEqual(self.status()['discovery_ok'],0)
        self.assertEqual(self.status()['devices_total'],1)
        self.assertEqual(s['collection_ok'],0)
        self.assertEqual(s['exit_status'],2)
        self.assertNotIn('sample_epoch',s)
        self.assertEqual(len(json.loads((self.p/'cache'/'discovery.json').read_text())),1)

    def test_invalid_short_json_option_is_a_visible_command_error(self):
        self.fix.write_text(json.dumps(self.fixture))
        env={**os.environ,'SMART_NOC_FIXTURE':str(self.fix),'SMART_NOC_CALL_LOG':str(self.log)}
        # Pass fixture environment to the real subprocess for this direct call.
        with patch.dict(os.environ,env):
            raw,rc,error=c.run_json([str(self.fake),'-a','-j=o','-d','megaraid,0','/dev/bus/0'],2)
        self.assertEqual(rc,1)
        sample=c.normalize(raw,rc,DEV,1000,error)
        self.assertEqual(sample['collection_ok'],0)
        self.assertIn('not recognized',sample['error'])
        self.assertNotIn('health_passed',sample)

    def test_all_eight_mixed_paths_are_queried_with_valid_json_options(self):
        entries=[{'name':'/dev/bus/0','type':dtype} for dtype in
                 ('megaraid,0','megaraid,1','sat+megaraid,2','sat+megaraid,3','sat+megaraid,4')]
        entries += [{'name':'/dev/disk/by-id/wwn-fixture-%s'%n,'type':dtype}
                    for n,dtype in enumerate(('scsi','sat','scsi'))]
        self.fixture={'scan':{'data':{'devices':entries}},
                      'query':{entry['type']+'|'+entry['name']:{'data':sas(),'exit':0} for entry in entries}}
        self.run_collect()
        self.assertEqual(self.status()['devices_total'],8)
        self.assertEqual(self.status()['devices_ok'],8)
        self.assertEqual(self.status()['devices_failed'],0)
        self.assertEqual(len(json.loads((self.p/'cache'/'discovery.json').read_text())),8)

    def test_malformed_json_does_not_publish_status_zero(self):
        self.run_collect()
        self.fixture['query']['megaraid,0|/dev/bus/0']={'stdout':'this is not json','exit':1}
        s=self.run_collect()
        self.assertEqual(s['collection_ok'],0)
        self.assertNotIn('exit_status',s)
        self.assertNotIn('sample_epoch',s)
        self.assertIn('this is not json',s['error'])
        self.assertIn('exit status 1',s['error'])

    def test_failing_disk_is_not_filtered_from_discovery(self):
        r=self.fixture['query']['megaraid,0|/dev/bus/0'];r['data']['smartctl']['exit_status']=8;r['exit']=8
        r['data']['smart_status']['passed']=False
        self.assertEqual(self.run_collect()['health_passed'],0)
        self.assertEqual(self.status()['devices_total'],1)

    def test_distinct_addresses_with_same_serial_remain_visible(self):
        self.fixture['scan']['data']['devices'].append({'name':'/dev/bus/0','type':'megaraid,1'})
        self.fixture['query']['megaraid,1|/dev/bus/0']={'data':sas(),'exit':0}
        self.run_collect()
        self.assertEqual(self.status()['devices_total'],2)
        self.assertEqual(len(list((self.p/'cache').glob('????????????????????????.json'))),2)

    def test_disappearing_metric_has_explicit_coverage_alarm(self):
        self.assertEqual(self.run_collect()['coverage_ok'],1)
        self.fixture['query']['megaraid,0|/dev/bus/0']['data'].pop('temperature')
        s=self.run_collect()
        self.assertEqual(s['coverage_ok'],0)
        self.assertIn('temperature',s['missing_metrics'])
        self.assertNotIn('temperature',s)
        self.fixture['query']['megaraid,0|/dev/bus/0']['data']=sas()
        self.assertEqual(self.run_collect()['coverage_ok'],1)

    def test_lock_prevents_overlapping_collectors(self):
        self.run_collect()
        old=(self.p/'cache'/'status.json').read_bytes()
        with (self.p/'state'/'collector.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.run_collect()
        self.assertEqual(old,(self.p/'cache'/'status.json').read_bytes())

    def test_corrupt_registry_does_not_replace_good_inventory(self):
        self.run_collect()
        old=(self.p/'cache'/'discovery.json').read_bytes()
        (self.p/'state'/'registry.json').write_text('corrupt')
        env={**os.environ,'SMART_NOC_FIXTURE':str(self.fix),'SMART_NOC_CALL_LOG':str(self.log)}
        p=subprocess.run([sys.executable,str(ROOT/'smart_noc_collect.py'),'--smartctl',str(self.fake),
                         '--cache-dir',str(self.p/'cache'),'--state-dir',str(self.p/'state')],env=env,capture_output=True,text=True)
        self.assertEqual(p.returncode,1)
        self.assertEqual(old,(self.p/'cache'/'discovery.json').read_bytes())

    def test_empty_inventory_is_a_visible_error(self):
        self.fixture['scan']={'data':{'devices':[]}}
        # No per-disk snapshot is expected in this case.
        self.fix.write_text(json.dumps(self.fixture))
        env={**os.environ,'SMART_NOC_FIXTURE':str(self.fix),'SMART_NOC_CALL_LOG':str(self.log)}
        p=subprocess.run([sys.executable,str(ROOT/'smart_noc_collect.py'),'--smartctl',str(self.fake),
                         '--cache-dir',str(self.p/'cache'),'--state-dir',str(self.p/'state')],env=env,capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(self.status()['discovery_ok'],0)
        self.assertEqual(self.status()['devices_total'],0)

    def test_existing_registry_gets_labels_without_new_scan_or_new_ids(self):
        self.run_collect()
        registry_path=self.p/'state'/'registry.json'
        registry=json.loads(registry_path.read_text())
        for dev in registry['devices'].values():dev.pop('display_name',None)
        registry_path.write_text(json.dumps(registry))
        ids=set(registry['devices'])
        scans_before=sum('--scan-open' in json.loads(line) for line in self.log.read_text().splitlines())
        self.run_collect(rescan=False)
        updated=json.loads(registry_path.read_text())
        self.assertEqual(set(updated['devices']),ids)
        self.assertEqual(scans_before,sum('--scan-open' in json.loads(line) for line in self.log.read_text().splitlines()))
        row=json.loads((self.p/'cache'/'discovery.json').read_text())[0]
        self.assertEqual(row['{#NAME}'],'bus/0 megaraid,0')
        self.assertTrue(row['{#DISPLAYNAME}'].startswith('megaraid,0 /dev/'))

    def test_failed_disk_retains_a_readable_discovery_label(self):
        self.fixture['query']['megaraid,0|/dev/bus/0']={'data':{'smartctl':{'exit_status':2}},'exit':2}
        sample=self.run_collect()
        self.assertEqual(sample['collection_ok'],0)
        row=json.loads((self.p/'cache'/'discovery.json').read_text())[0]
        self.assertEqual(row['{#NOCID}'],DEV['id'])
        self.assertTrue(row['{#DISPLAYNAME}'].startswith('megaraid,0 /dev/'))


class Template(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:import yaml
        except ImportError:raise unittest.SkipTest('PyYAML required only for validating the template, not by the collector')
        cls.doc=yaml.safe_load((ROOT/'smart_noc_zabbix60.yaml').read_text())['zabbix_export']
        cls.t=cls.doc['templates'][0];cls.r=cls.t['discovery_rules'][0]

    def test_format_uuid_uniqueness(self):
        self.assertEqual(self.doc['version'],'6.0')
        ids=[]
        def walk(x):
            if isinstance(x,dict):
                if 'uuid' in x:ids.append(x['uuid'])
                for v in x.values():walk(v)
            elif isinstance(x,list):
                for v in x:walk(v)
        walk(self.doc)
        self.assertEqual(len(ids),len(set(ids)))
        self.assertTrue(all(re.fullmatch('[0-9a-f]{32}',i) for i in ids))
        for ident in ids:
            # Exact version/variant requirement of CApiInputValidator::validateUuid.
            self.assertEqual(uuid.UUID(ident).version,4,ident)
            raw=bytes.fromhex(ident)
            self.assertEqual(raw[6] & 0xf0,0x40,ident)
            self.assertEqual(raw[8] & 0xc0,0x80,ident)

    def test_uuid4_regression_rejects_previous_uuid5(self):
        previous=uuid.uuid5(uuid.NAMESPACE_DNS,'smart-noc').hex
        raw=bytes.fromhex(previous)
        self.assertNotEqual(raw[6] & 0xf0,0x40)
        self.assertNotEqual(uuid.UUID(previous).version,4)

    def test_all_references_resolve(self):
        keys={i['key'] for i in self.t['items']+self.r['item_prototypes']}
        self.assertEqual(len(keys),len(self.t['items']+self.r['item_prototypes']))
        for i in self.t['items']+self.r['item_prototypes']:
            if 'master_item' in i:self.assertIn(i['master_item']['key'],keys)
        for tr in self.triggers():
            refs=re.findall('/'+re.escape(self.t['template'])+r'/([^,()]+(?:\[[^\]]*\])?)',tr['expression'])
            self.assertTrue(refs,tr['expression'])
            for k in refs:self.assertIn(k,keys)

    def triggers(self):
        return self.doc['triggers']+[tr for i in self.r['item_prototypes'] for tr in i.get('trigger_prototypes',[])]

    def test_automatic_recovery_and_persistent_bits(self):
        for t in self.triggers():
            self.assertEqual(t['recovery_mode'],'EXPRESSION')
            self.assertEqual(t['manual_close'],'NO')
            # 6.0 export enum: DISABLED means no tag correlation / close all.
            self.assertEqual(t['correlation_mode'],'DISABLED')
        es=next(i for i in self.r['item_prototypes'] if i['key'].startswith('smart.noc.exit_status['))
        self.assertEqual(len(es['trigger_prototypes']),8)
        for t in es['trigger_prototypes']:
            self.assertNotIn('#2',t['expression'])
            self.assertNotIn('count(',t['expression'])

    def test_temperature_regular_samples_and_clock_monitor(self):
        temp=next(i for i in self.r['item_prototypes'] if i['key'].startswith('smart.noc.temperature['))
        self.assertEqual(len(temp['preprocessing']),1)
        self.assertTrue(any('fuzzytime' in tr['expression'] for tr in self.doc['triggers']))

    def test_readable_names_preserve_keys_filters_and_trigger_dependencies(self):
        self.assertTrue(all(cond['macro']=='{#NAME}' for cond in self.r['filter']['conditions']))
        for item in self.r['item_prototypes']:
            self.assertIn('{#DISPLAYNAME}',item['name'])
            self.assertIn('{#NOCID}',item['key'])
            self.assertNotIn('{#DISPLAYNAME}',item['key'])
        triggers=list(self.triggers())
        known={(tr['name'],tr['expression']) for tr in triggers}
        for tr in triggers:
            self.assertNotIn('{#DISPLAYNAME}',tr['expression'])
            if tr['name'].startswith('NOC disco '):self.assertIn('{#DISPLAYNAME}',tr['name'])
            for dep in tr.get('dependencies',[]):self.assertIn((dep['name'],dep['expression']),known)

    def test_optional_features_discovery_is_exact(self):
        samples=[c.normalize(sas(),0,DEV,1000),c.normalize(nvme(),0,DEV,1000)]
        for sample in samples:
            tokens=' '.join(sorted(c.features(sample)))
            discovered=set()
            for over in self.r['overrides']:
                if re.search(over['filter']['conditions'][0]['value'],tokens):
                    matches=[i for i in self.r['item_prototypes'] if re.search(over['operations'][0]['value'],i['name'])]
                    self.assertEqual(len(matches),1,over['name'])
                    discovered.add(matches[0]['key'])
            if sample['protocol']=='scsi':
                self.assertTrue(any('grown_defects[' in k for k in discovered))
                self.assertFalse(any('attr.' in k or 'critical_warning[' in k for k in discovered))
            else:self.assertTrue(any('critical_warning[' in k for k in discovered))


if __name__=='__main__':unittest.main(verbosity=2)
