"""Lightweight server-side voice announcements for biometric punches (Windows SAPI / macOS say)."""
import logging
import os
import queue
import re
import subprocess
import sys
import threading

from django.utils import timezone

logger = logging.getLogger("core")

_SPEAK_QUEUE = queue.Queue(maxsize=20)
_WORKER_LOCK = threading.Lock()
_WORKER_STARTED = False


_DEFAULT_TEMPLATES = {
    "en": {
        "welcome": "Welcome, {name}",
        "late": "Welcome, {name}. You are late.",
        "goodbye": "Goodbye, {name}",
        "birthday": "Happy Birthday!",
    },
    "hi": {
        "welcome": "नमस्ते {name}",
        "late": "नमस्ते {name}, आप देर से आए हैं।",
        "goodbye": "अलविदा {name}",
        "birthday": "जन्मदिन की हार्दिक शुभकामनाएं!",
    },
    "mr": {
        "welcome": "नमस्कार {name}",
        "late": "नमस्कार {name}, तुम्हाला उशीर झाला आहे.",
        "goodbye": "निरोप {name}",
        "birthday": "वाढदिवसाच्या हार्दिक शुभेच्छा!",
    },
}

_CULTURE_MAP = {
    "en": "en-IN",
    "hi": "hi-IN",
    "mr": "mr-IN",
}


def clean_speaker_name(name):
    """Normalize an employee name so built-in TTS pronounces it cleanly."""
    s = (name or "").strip()
    s = re.sub(r"\bDr\.?\b", "Doctor", s, flags=re.IGNORECASE)
    s = re.sub(r"\bMr\.?\b", "Mister", s, flags=re.IGNORECASE)
    s = re.sub(r"\bMrs\.?\b", "Misses", s, flags=re.IGNORECASE)
    s = re.sub(r"\bMs\.?\b", "Miss", s, flags=re.IGNORECASE)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip() or "Employee"


def _format_speaker_phrase(kind, name, settings=None):
    if settings is None:
        from .models import SystemSetting
        settings = SystemSetting.get()
    lang = (getattr(settings, "speaker_language", "en") or "en").strip()
    tpl_field = {
        "welcome": "speaker_welcome_template",
        "late": "speaker_late_template",
        "goodbye": "speaker_goodbye_template",
    }[kind]
    custom = (getattr(settings, tpl_field, "") or "").strip()
    template = custom or _DEFAULT_TEMPLATES.get(lang, _DEFAULT_TEMPLATES["en"])[kind]
    return template.replace("{name}", name)


def build_punch_announcement(employee, punch_time, punch_state=0, settings=None):
    """Return the spoken phrase for an employee punch (Welcome / You are late / Goodbye + Birthday)."""
    import datetime as dt
    from attendance.engine import compute_attendance
    from .celebrations import _matches_month_day
    from .models import SystemSetting

    settings = settings or SystemSetting.get()
    name = clean_speaker_name(getattr(employee, "name", ""))
    if punch_state == 1:
        return _format_speaker_phrase("goodbye", name, settings=settings)

    local_dt = timezone.localtime(punch_time) if timezone.is_aware(punch_time) else punch_time
    d = local_dt.date()
    kind = "welcome"
    try:
        rec = compute_attendance([employee], d, d, today=d)[employee.pk][d]
        if rec.first_in and rec.last_out:
            first_t = rec.first_in.time() if isinstance(rec.first_in, dt.datetime) else rec.first_in
            last_t = rec.last_out.time() if isinstance(rec.last_out, dt.datetime) else rec.last_out
            if local_dt.time() > first_t or (local_dt.time() == last_t and last_t != first_t):
                return _format_speaker_phrase("goodbye", name, settings=settings)
        if rec.is_late:
            kind = "late"
    except Exception:
        logger.debug("Could not check attendance status for %s", name, exc_info=True)

    phrase = _format_speaker_phrase(kind, name, settings=settings)
    if _matches_month_day(getattr(employee, "birthday", None), d):
        lang = (getattr(settings, "speaker_language", "en") or "en").strip()
        bday_wish = _DEFAULT_TEMPLATES.get(lang, _DEFAULT_TEMPLATES["en"])["birthday"]
        phrase = f"{phrase}. {bday_wish}" if not phrase.endswith((".", "!", "।")) else f"{phrase} {bday_wish}"
    return phrase


def _windows_tts_script(culture):
    """Return a PowerShell script that prefers Windows 10/11 OneCore voices (for hi-IN / mr-IN) and falls back to SAPI5."""
    prefs = [culture]
    for fb in ("hi-IN", "en-IN"):
        if fb not in prefs:
            prefs.append(fb)
    pref_list = ", ".join(f"'{p}'" for p in prefs)
    return (
        "$text = $env:BIOATTEND_TTS_TEXT; "
        f"$prefs = @({pref_list}); "
        "$spoken = $false; "
        "try { "
        "  Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "  $null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]; "
        "  $null = [Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType=WindowsRuntime]; "
        "  $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
        "  function Await-WinRT($op, $resType) { "
        "    $t = $asTaskGeneric.MakeGenericMethod($resType).Invoke($null, @($op)); "
        "    $t.Wait(-1) | Out-Null; "
        "    return $t.Result "
        "  }; "
        "  $synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer; "
        "  $allVoices = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices; "
        "  $picked = $null; "
        "  foreach ($p in $prefs) { "
        "    $picked = $allVoices | Where-Object { $_.Language -eq $p -or $_.Language -like ($p.Split('-')[0] + '-*') } | Select-Object -First 1; "
        "    if ($picked) { break } "
        "  }; "
        "  if ($picked) { $synth.Voice = $picked }; "
        "  $stream = Await-WinRT ($synth.SynthesizeTextToStreamAsync($text)) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream]); "
        "  $size = [uint32]$stream.Size; "
        "  $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0)); "
        "  $null = Await-WinRT ($reader.LoadAsync($size)) ([uint32]); "
        "  $bytes = New-Object byte[] $size; "
        "  $reader.ReadBytes($bytes); "
        "  $ms = New-Object System.IO.MemoryStream(,$bytes); "
        "  $player = New-Object System.Media.SoundPlayer($ms); "
        "  $player.PlaySync(); "
        "  $player.Dispose(); $ms.Dispose(); $reader.Dispose(); $stream.Dispose(); $synth.Dispose(); "
        "  $spoken = $true "
        "} catch { $spoken = $false }; "
        "if (-not $spoken) { "
        "  Add-Type -AssemblyName System.Speech; "
        "  $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "  $voices = $s.GetInstalledVoices(); "
        "  $v = $null; "
        "  foreach ($p in $prefs) { "
        "    $v = $voices | Where-Object { $_.VoiceInfo.Culture.Name -eq $p } | Select-Object -First 1; "
        "    if ($v) { break } "
        "  }; "
        "  if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
        "  $s.Speak($text) "
        "}"
    )


def speak_text(text, lang="en"):
    """Speak `text` synchronously using the OS built-in offline TTS engine."""
    if not text or "test" in sys.argv:
        return False
    culture = _CULTURE_MAP.get(lang, "en-IN")
    try:
        if sys.platform == "win32":
            ps = _windows_tts_script(culture)
            env = dict(os.environ, BIOATTEND_TTS_TEXT=text)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                env=env, timeout=20, check=False, creationflags=creationflags,
                capture_output=True, text=True,
            )
            if proc.returncode != 0:
                logger.warning("Windows TTS exited %s: %s", proc.returncode, (proc.stderr or "").strip())
                return False
            return True
        if sys.platform == "darwin":
            subprocess.run(
                ["say", text], timeout=15, check=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return True
    except Exception:
        logger.debug("Speaker announcement failed", exc_info=True)
    return False


def _speaker_loop():
    while True:
        item = _SPEAK_QUEUE.get()
        try:
            if isinstance(item, tuple):
                text, lang = item
            else:
                text, lang = item, "en"
            speak_text(text, lang=lang)
        finally:
            _SPEAK_QUEUE.task_done()


def _ensure_worker():
    global _WORKER_STARTED
    if _WORKER_STARTED:
        return
    with _WORKER_LOCK:
        if not _WORKER_STARTED:
            t = threading.Thread(target=_speaker_loop, daemon=True, name="punch-speaker")
            t.start()
            _WORKER_STARTED = True


def enqueue_speech(text, lang="en"):
    if not text:
        return False
    _ensure_worker()
    try:
        _SPEAK_QUEUE.put_nowait((text, lang))
        return True
    except queue.Full:
        return False


def announce_punch(employee, punch_time, punch_state=0):
    """Queue a voice announcement for a fresh live/polled punch when enabled in Settings."""
    if employee is None:
        return False
    from .models import SystemSetting

    settings = SystemSetting.get()
    if not settings.speak_on_punch:
        return False

    now = timezone.now()
    aware_pt = punch_time if timezone.is_aware(punch_time) else timezone.make_aware(punch_time, timezone.get_current_timezone())
    age = (now - aware_pt).total_seconds()
    if age > 90 or age < -300:
        return False

    phrase = build_punch_announcement(employee, aware_pt, punch_state=punch_state, settings=settings)
    lang = getattr(settings, "speaker_language", "en") or "en"
    return enqueue_speech(phrase, lang=lang)
