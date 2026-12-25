"""icehouse.json (the launcher's own settings) and an engine's config.json (only the keys we know, the rest is kept)."""
import json
import os
import shutil
import threading
import time

PREFS = "icehouse.json"
BUSY_WAIT = 1.0                     # seconds to wait for a file that an antivirus holds for a moment
DEFAULTS = {"backup": True, "hide": False, "stable": False, "diag": False, "auto_rosters": False, "auto_ratings": False, "ask_mods": True,
            "dlss5_own": False}
PRIORITIES = ("normal", "higher", "high")
_lock = threading.RLock()

SIZES = {"720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440), "4K": (3840, 2160)}
DISPLAYS = ("window", "borderless", "fullscreen")
LANGUAGES = {"en": 1, "fr": 2, "de": 4, "ru": 8, "fi": 12, "sv": 13, "cs": 23}      # PS4 system language numbers
SWITCHES = {                        # name -> (section, key, value when the file has none)
    "hdr": ("GPU", "hdr_allowed", False), "fsr": ("GPU", "fsr_enabled", True), "smooth": ("GPU", "ignore_flip_rate", True),
    "pro": ("General", "neo_mode", False), "shaders": ("Vulkan", "pipeline_cache_enabled", True),
    "one_player": ("Input", "merge_controllers", False), "motion": ("Input", "motion_controls_enabled", True),
    "fps": ("General", "show_fps_counter", False), "dlss5": ("GPU", "dlss_nr", False)}
UPSCALERS = {"off": "off", "fsr": "fsr1", "dlss": "dlss"}       # an engine without DLSS only knows fsr_enabled
FIRST = (("display", "fullscreen"), ("size", "1080p"))         # what a new player starts with
CAPS = (60, 90, 120, 144)            # the game's own is 60


def _patient(fn):
    until = time.monotonic() + BUSY_WAIT
    while True:
        try:
            return fn()
        except PermissionError:
            if time.monotonic() >= until:
                raise
            time.sleep(0.05)


def read_json(path):
    def read():
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    return _patient(read)


def write_json(path, data):
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def write_text(path, text):
    """Through a temporary file, so a crash never leaves half a file."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        _patient(lambda: os.replace(tmp, path))
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def load(root):
    try:
        data = read_json(os.path.join(root, PREFS))
    except (OSError, ValueError):
        data = {}
    return {**DEFAULTS, **(data if isinstance(data, dict) else {})}


def update(root, **changes):
    """Change some keys (None removes one). A file that can't be read now is not written over."""
    with _lock:
        path = os.path.join(root, PREFS)
        try:
            data = read_json(path)
        except (FileNotFoundError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        for key, value in changes.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        os.makedirs(root, exist_ok=True)
        write_json(path, data)


# ---- an engine's config.json --------------------------------------------------------------------------------------
def _section(data, name):
    value = data.get(name)
    return value if isinstance(value, dict) else {}


def read_engine(path):
    """The engine's settings as the page shows them. A missing or broken file gives the engine's own defaults."""
    try:
        data = read_json(path)
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    gpu = _section(data, "GPU")
    size = (gpu.get("window_width", 1280), gpu.get("window_height", 720))
    out = {name: bool(_section(data, s).get(k, d)) for name, (s, k, d) in SWITCHES.items()}
    out["display"] = "window" if not gpu.get("full_screen") else \
        "fullscreen" if gpu.get("full_screen_mode") == "Fullscreen" else "borderless"
    out["size"] = next((n for n, wh in SIZES.items() if wh == size), f"{size[0]}x{size[1]}")
    out["memory"] = _section(data, "General").get("extra_dmem_in_mbytes", 0)
    out["vsync"] = gpu.get("present_mode", "Mailbox") == "Fifo"
    # RCAS attenuation: 0 is the sharpest, 1000 (one stop) the softest that we offer. Switched off counts as 0 %.
    att = gpu.get("rcas_attenuation", 250)
    out["sharpen"] = 0 if not gpu.get("rcas_enabled", True) or not isinstance(att, (int, float)) \
        else max(1, min(100, round(100 - att / 10)))
    named = next((n for n, v in UPSCALERS.items() if v == gpu.get("upscaler")), None)
    out["upscale"] = named or ("fsr" if out["fsr"] else "off")
    extra = gpu.get("frame_gen_frames", 1)
    out["frames"] = max(1, min(3, extra)) if gpu.get("frame_gen") == "dlss" and isinstance(extra, int) else 0
    out["cap"] = gpu.get("vblank_frequency", 60)
    number = _section(data, "General").get("console_language", 1)
    out["language"] = next((n for n, v in LANGUAGES.items() if v == number), "en")
    return out


def engine_changes(name, value):
    """One setting of the page -> [(section, key, value)]. ValueError for anything we don't know."""
    if name == "memory" and isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return [("General", "extra_dmem_in_mbytes", value)]
    if name in SWITCHES and isinstance(value, bool):
        s, k, _ = SWITCHES[name]
        return [(s, k, value)]
    if name == "vsync" and isinstance(value, bool):
        return [("GPU", "present_mode", "Fifo" if value else "Mailbox")]
    if name == "display" and value in DISPLAYS:
        return [("GPU", "full_screen", value != "window"),
                ("GPU", "full_screen_mode", "Fullscreen" if value == "fullscreen" else "Windowed")]
    if name == "size" and value in SIZES:
        return [("GPU", "window_width", SIZES[value][0]), ("GPU", "window_height", SIZES[value][1])]
    if name == "upscale" and value in UPSCALERS:
        return [("GPU", "upscaler", UPSCALERS[value]), ("GPU", "fsr_enabled", value == "fsr")]
    if name == "frames" and value in (0, 1, 2, 3) and not isinstance(value, bool):
        return [("GPU", "frame_gen", "dlss" if value else "off")] + ([("GPU", "frame_gen_frames", value)] if value else [])
    if name == "dlss5_file" and isinstance(value, str):
        return [("GPU", "dlss_nr_dll", value)]
    if name == "cap" and value in CAPS and not isinstance(value, bool):
        return [("GPU", "vblank_frequency", value)]
    if name == "sharpen" and isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100:
        return [("GPU", "rcas_enabled", value > 0)] + ([("GPU", "rcas_attenuation", (100 - value) * 10)] if value else [])
    if name == "language" and value in LANGUAGES:
        return [("General", "console_language", LANGUAGES[value])]
    raise ValueError(f"unknown setting {name!r}")


def write_engine(path, name, value):
    """Change one setting and keep every other key. The first change keeps a copy of the file as it was. A file that is
    there but can't be read is left alone."""
    changes = engine_changes(name, value)
    with _lock:
        try:
            data = read_json(path)
            if not isinstance(data, dict):
                raise ValueError("The engine's config.json is damaged.")
            keep = path + ".before-icehouse"
            if not os.path.exists(keep):
                shutil.copy2(path, keep)
        except FileNotFoundError:
            data = {}
        for section, key, new in changes:
            if not isinstance(data.get(section), dict):
                data[section] = {}
            data[section][key] = new
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_json(path, data)
