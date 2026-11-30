import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
import collector as c
import install
from test_monitor import JS, PM

class LXC(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for name in ('CGROUP','PCI','PROC'):
            p=self.root/name;p.mkdir()
            patcher=patch.object(c,name,p);patcher.start();self.addCleanup(patcher.stop)
        self.cg=c.CGROUP/'lxc/201';self.cg.mkdir(parents=True)
        self.other=c.CGROUP/'lxc/2010';self.other.mkdir()
        self.write(self.cg,{'cpu.stat':'usage_usec 1000000\n','cgroup.events':'populated 1\n','cpuset.cpus.effective':'2-3,24-25','cpu.max':'200000 100000','memory.max':'1000','memory.current':'600','memory.stat':'file 200\nshmem 20\nslab_reclaimable 30\nanon 200\nkernel 100\n','memory.swap.max':'500','memory.swap.current':'50'})
        self.write(self.other,{'cpu.stat':'usage_usec 100','cgroup.events':'populated 1'})
        self.host=dict(model='test',threads=[dict(id=i,core=str(i%22),socket='0',usage=91,mhz=2200) for i in range(44)])
        self.nvidia=dict(bus='0000:03:00.0',vendor='NVIDIA',name='3090',minor='1',index='0',usage=99,vram_used=22000,vram_total=24576,temp=54,fan=56,power=168,power_limit=390)
    def write(self,p,values):
        for k,v in values.items():(p/k).write_text(v)
    def test_cpu_memory(self):
        prev={};state={};conf=b'cores: 4\nmemory: 1\n'
        a=c.ct_sample('201',conf,self.host,state,prev,10)
        self.assertIsNone(a['cpu']['usage'])
        self.write(self.cg,{'cpu.stat':'usage_usec 2000000\n'})
        b=c.ct_sample('201',conf,self.host,state,prev,11)
        self.assertEqual(b['cpu']['usage'],50)
        self.assertEqual(b['cpu']['capacity'],2)
        self.assertEqual([t['id'] for t in b['cpu']['threads']],[2,3,24,25])
        self.assertTrue(all(t['usage'] is None and t['mhz'] is None for t in b['cpu']['threads']))
        self.assertEqual(b['cpu']['cores'],2)
        m=b['memory'];self.assertEqual((m['current'],m['cache'],m['used'],m['free'],m['swap_used']),(600,210,390,400,50))
        self.assertEqual(m['total'],m['used']+m['cache']+m['free'])
        self.assertIsNone(m['available'])
        self.assertIsNone(c.ct_sample('201',conf+b'\n',self.host,state,prev,12)['cpu']['usage'])
    def test_pve_namespace_cpuset(self):
        self.write(self.cg,{'cpuset.cpus.effective':'0-43','cpu.max':'max 100000'})
        ns=self.cg/'ns';ns.mkdir()
        self.write(ns,{'cpuset.cpus.effective':'2-9,24-31','cpu.max':'max 100000'})
        data=c.ct_sample('201',b'cores: 16\n',self.host,{}, {},10)
        self.assertEqual(data['cpu']['capacity'],16)
        self.assertEqual(data['cpu']['cores'],8)
        self.assertEqual([t['id'] for t in data['cpu']['threads']],list(range(2,10))+list(range(24,32)))
        self.assertTrue(all(t['usage'] is None for t in data['cpu']['threads']))
    def test_cpu_ids_before_host_snapshot(self):
        data=c.ct_sample('201',b'',{}, {},{},10)
        self.assertEqual([t['id'] for t in data['cpu']['threads']],[2,3,24,25])
    def test_parent_limits_and_unlimited(self):
        self.write(self.cg.parent,{'cpu.max':'100000 100000','memory.max':'800'})
        self.assertEqual(c.cpu_capacity(self.cg,{2,3,24,25}),1)
        self.assertEqual(c.ct_memory(self.cg)['total'],800)
        self.write(self.cg.parent,{'memory.max':'max'});self.write(self.cg,{'memory.max':'max'})
        self.assertIsNone(c.ct_memory(self.cg)['total'])
        self.assertIsNone(c.ct_memory(self.cg)['free'])
    def test_gpu_mapping_and_isolation(self):
        config='dev0: /dev/nvidia1\nlxc.cgroup2.devices.allow: c 195:* rwm\n[snap]\ndev1: /dev/nvidia0\n'
        self.assertEqual(c.configured_gpu_paths(config),{'/dev/nvidia1'})
        self.assertEqual(list(c.mapped_gpus(config,[self.nvidia])),[self.nvidia])
        self.assertEqual(list(c.mapped_gpus('dev0: /dev/nvidia0',[self.nvidia])),[])
        compute={'buses':{self.nvidia['bus']},'incomplete':set(),'entries':[(self.nvidia['bus'],'/lxc/201/ns',1000,self.cg.stat().st_ino),(self.nvidia['bus'],'/lxc/2010/ns',2000,self.other.stat().st_ino),(self.nvidia['bus'],'/lxc/201/ns',500,-1)]}
        g=c.container_gpu(self.nvidia,self.cg,compute)
        self.assertEqual(g['vram_used'],1000);self.assertIsNone(g['usage']);self.assertEqual(g['temp'],54);self.assertEqual(g['device_usage'],99)
        self.assertEqual(c.container_gpu(self.nvidia,self.other,compute)['vram_used'],2000)
        self.assertIsNone(c.container_gpu(self.nvidia,self.cg,None)['vram_used'])
        compute['incomplete'].add(self.nvidia['bus']);self.assertIsNone(c.container_gpu(self.nvidia,self.cg,compute)['vram_used'])
        self.assertIsNone(c.container_gpu(self.nvidia,None,compute)['temp'])
    def test_gpu_process_sample(self):
        pid=c.PROC/'123';pid.mkdir();self.write(pid,{'cgroup':'0::/lxc/201/ns/system.slice/llama.service\n'})
        with patch.object(c.shutil,'which',return_value='/usr/bin/nvidia-smi'),patch.object(c.subprocess,'run',side_effect=[SimpleNamespace(stdout='GPU-test, 00000000:03:00.0\n'),SimpleNamespace(stdout='GPU-test, 123, 8192\n')]):
            sample=c.nvidia_compute_sample([self.nvidia])
        self.assertEqual(c.container_gpu(self.nvidia,self.cg,sample)['vram_used'],8192)
        with patch.object(c.shutil,'which',return_value='/usr/bin/nvidia-smi'),patch.object(c.subprocess,'run',side_effect=[SimpleNamespace(stdout='GPU-test, 00000000:03:00.0\n'),SimpleNamespace(stdout='GPU-test, 123, N/A\n')]):
            sample=c.nvidia_compute_sample([self.nvidia])
        self.assertIsNone(c.container_gpu(self.nvidia,self.cg,sample)['vram_used'])
    def test_drm_mapping(self):
        g=dict(bus='0000:04:00.0',vendor='AMD',driver='amdgpu',name='Radeon')
        (c.PCI/g['bus']/'drm/renderD128').mkdir(parents=True)
        self.assertEqual(list(c.mapped_gpus('lxc.mount.entry: /dev/dri/renderD128 dev/dri/renderD128 none bind',[g])),[g])
        self.assertIsNone(c.container_gpu(g,self.cg,None)['vram_used'])
    def test_stopped(self):
        self.write(self.cg,{'cgroup.events':'populated 0'})
        d=c.ct_sample('201',b'',self.host,{}, {},10)
        self.assertEqual(d['status'],'unavailable');self.assertEqual(d['cpu']['threads'],[]);self.assertIsNone(d['memory']['current'])
    def test_upgrade_and_api_acl(self):
        oldpm=(ROOT/'src/legacy/endpoint-v0.1.7.pm').read_text()
        oldjs=(ROOT/'src/legacy/dashboard-v0.1.7.js').read_text()
        j0,p0=install.plan(JS,PM)
        self.assertEqual(install.plan(JS+oldjs,oldpm+PM),(j0,p0))
        self.assertEqual(install.plan(JS+oldjs,oldpm+PM,True),(JS,PM))
        self.assertIn("['perm', '/vms/{vmid}', ['VM.Audit']]",p0)
        self.assertIn('protected => 1',p0)
        self.assertIn('delete $data->{config_sha256}',p0)
        self.assertTrue(install.known_collector((ROOT/'src/legacy/collector-v0.1.7.py').read_bytes()))
        self.assertNotIn('hardware-monitor-lxc',oldpm)

if __name__=='__main__':unittest.main()
