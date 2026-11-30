import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class MicBufferTests(unittest.TestCase):
    def test_compiled_sample_order_mute_and_overrun(self):
        compiler = os.environ.get("CXX") or shutil.which("c++") or shutil.which("g++")
        if not compiler:
            self.skipTest("Set CXX to a host C++17 compiler to run the microphone sample test")
        cmd = [compiler]
        if Path(compiler).stem == "zig":
            cmd.append("c++")
        src = Path(__file__).with_name("mic_buffer_test.cpp")
        with tempfile.TemporaryDirectory() as temp:
            binary = Path(temp) / ("mic_test.exe" if os.name == "nt" else "mic_test")
            subprocess.run([*cmd, "-std=c++17", str(src), "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)
