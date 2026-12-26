"""A sound system of its own for tests: PipeWire, WirePlumber and the PulseAudio side in a throwaway folder, without any hardware. It has
two silent outputs, "headphones" (the chosen one) and "jack". What a test does there never reaches the real one."""
import os, shutil, subprocess, time


class SoundBox:
    def __init__(self, folder):
        self.run_dir = os.path.join(folder, "run")
        os.makedirs(self.run_dir, mode=0o700, exist_ok=True)
        conf = os.path.join(folder, "wp")
        shutil.copytree("/usr/share/wireplumber", conf)
        for d, name in (("main.lua.d", "alsa_monitor"), ("main.lua.d", "v4l2_monitor"), ("main.lua.d", "libcamera_monitor"), ("bluetooth.lua.d", "bluez_monitor")):
            with open(f"{conf}/{d}/89-none-{name}.lua", "w") as f:
                f.write(f"if {name} then {name}.enabled = false end\n")
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith(("PULSE", "PIPEWIRE"))}, "XDG_RUNTIME_DIR": self.run_dir,
                    "XDG_STATE_HOME": folder + "/state", "XDG_CONFIG_HOME": folder + "/config", "WIREPLUMBER_CONFIG_DIR": conf, "LC_ALL": "C.UTF-8",
                    "GIO_USE_VFS": "local", "GVFS_DISABLE_FUSE": "1"}
        self.log, self.parts = open(folder + "/soundbox.log", "w"), {}
        self.start()

    def start(self):
        for name in ("pipewire", "wireplumber", "pipewire-pulse"):
            self.parts[name] = subprocess.Popen(["dbus-run-session", "--", name] if name == "wireplumber" else [name], env=self.env,
                                                stdout=self.log, stderr=self.log, start_new_session=True)
            time.sleep(0.3)
        end = time.monotonic() + 10
        while "Server Name" not in self.pactl("info"):
            if time.monotonic() > end:
                raise RuntimeError("the test's sound system does not start: " + self.log.name)
            time.sleep(0.1)
        for name in ("headphones", "jack"):
            self.pactl("load-module", "module-null-sink", "sink_name=" + name)
        self.pactl("set-default-sink", "headphones")

    def pactl(self, *words):
        return subprocess.run(["pactl", *words], env=self.env, capture_output=True, text=True, timeout=10).stdout

    def default(self):
        return self.pactl("get-default-sink").strip()

    def stop(self):
        for p in reversed(self.parts.values()):
            try:
                os.killpg(p.pid, 9)
            except ProcessLookupError:
                pass
            p.wait()

    def close(self):
        self.stop()
        self.log.close()
