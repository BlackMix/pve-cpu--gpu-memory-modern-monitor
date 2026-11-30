import errno
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import collector as c

class PerfCPU(unittest.TestCase):
    def test_scoped_delta_cleanup_and_zero(self):
        with tempfile.TemporaryDirectory() as d:
            cg=Path(d)
            clocks=c.ContainerCPUClock()
            clocks.budget=16
            fds=[]
            def open_counter(directory,cpu):
                self.assertEqual(os.fstat(directory).st_ino,cg.stat().st_ino)
                fd=os.open('/dev/null',os.O_RDONLY);fds.append(fd);return fd
            readings=[0,0,750_000_000,0]
            with patch.object(c,'open_cpu_clock',side_effect=open_counter), patch.object(c.os,'read',side_effect=[struct.pack('=Q',x) for x in readings]),patch.object(c.time,'monotonic_ns',side_effect=[100,200,1_000_000_100,1_000_000_200]):
                a,st,keys=clocks.sample('201',cg,{2,24})
                self.assertEqual(st,'warming');self.assertEqual(a,{2:None,24:None})
                b,st,keys=clocks.sample('201',cg,{2,24})
                self.assertEqual(st,'ready');self.assertEqual(b,{2:75.0,24:0.0})
            clocks.retain(set());self.assertFalse(clocks.entries)
            for fd in fds:
                with self.assertRaises(OSError):os.fstat(fd)
    def test_permission_failure_and_retry(self):
        with tempfile.TemporaryDirectory() as d:
            clocks=c.ContainerCPUClock();clocks.budget=16
            with patch.object(c,'open_cpu_clock',side_effect=OSError(errno.EACCES,'denied')) as op:
                a,st,keys=clocks.sample('201',Path(d),{2})
                self.assertEqual((a,st),({2:None},'unsupported'))
                clocks.sample('201',Path(d),{2});self.assertEqual(op.call_count,1)
                clocks.retain(set());self.assertFalse(clocks.retry)
    def test_abi(self):
        from unittest.mock import MagicMock
        import ctypes
        lib=MagicMock()
        def check(nr,attr,pid,cpu,group,flags):
            self.assertEqual((nr.value,pid.value,cpu.value,group.value,flags.value),(298,7,24,-1,12))
            self.assertEqual(struct.unpack('=II7Q',ctypes.string_at(attr,64)),(1,64,0,0,0,0,0,0,0))
            return 42
        lib.syscall.side_effect=check
        with patch.object(c.platform,'machine',return_value='x86_64'),patch.object(c.ctypes,'CDLL',return_value=lib):
            self.assertEqual(c.open_cpu_clock(7,24),42)
