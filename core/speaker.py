"""Server-side voice announcements for biometric punches (Edge neural TTS with local cache + OS fallback)."""
import hashlib
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading

from django.conf import settings as django_settings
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

_NEURAL_VOICE_MAP = {
    "en": "en-IN-NeerjaNeural",
    "hi": "hi-IN-SwaraNeural",
    "mr": "mr-IN-AarohiNeural",
}

_SPECIAL_DAYS = {
    (1, 1): {
        "en": "Happy New Year!",
        "hi": "नव वर्ष की हार्दिक शुभकामनाएं!",
        "mr": "नवीन वर्षाच्या हार्दिक शुभेच्छा!",
    },
    (1, 26): {
        "en": "Happy Republic Day!",
        "hi": "गणतंत्र दिवस की हार्दिक शुभकामनाएं!",
        "mr": "प्रजासत्ताक दिनाच्या हार्दिक शुभेच्छा!",
    },
    (2, 19): {
        "en": "Remembering Chhatrapati Shivaji Maharaj on Shiv Jayanti!",
        "hi": "छत्रपति शिवाजी महाराज जयंती पर सादर नमन!",
        "mr": "छत्रपती शिवाजी महाराज जयंतीनिमित्त विनम्र अभिवादन!",
    },
    (3, 8): {
        "en": "Happy Women's Day!",
        "hi": "अंतरराष्ट्रीय महिला दिवस की हार्दिक शुभकामनाएं!",
        "mr": "जागतिक महिला दिनाच्या हार्दिक शुभेच्छा!",
    },
    (4, 7): {
        "en": "Happy World Health Day!",
        "hi": "विश्व स्वास्थ्य दिवस की हार्दिक शुभकामनाएं!",
        "mr": "जागतिक आरोग्य दिनाच्या हार्दिक शुभेच्छा!",
    },
    (4, 14): {
        "en": "Remembering Doctor Babasaheb Ambedkar on Ambedkar Jayanti.",
        "hi": "डॉक्टर भीमराव अंबेडकर जयंती पर सादर नमन!",
        "mr": "डॉक्टर बाबासाहेब आंबेडकर जयंतीनिमित्त विनम्र अभिवादन!",
    },
    (5, 1): {
        "en": "Happy Maharashtra Day!",
        "hi": "महाराष्ट्र दिवस की हार्दिक शुभकामनाएं!",
        "mr": "महाराष्ट्र दिन आणि कामगार दिनाच्या हार्दिक शुभेच्छा!",
    },
    (5, 12): {
        "en": "Happy International Nurses Day!",
        "hi": "अंतरराष्ट्रीय नर्स दिवस की हार्दिक शुभकामनाएं!",
        "mr": "जागतिक परिचारिका दिनाच्या हार्दिक शुभेच्छा!",
    },
    (6, 21): {
        "en": "Happy International Yoga Day!",
        "hi": "अंतरराष्ट्रीय योग दिवस की हार्दिक शुभकामनाएं!",
        "mr": "जागतिक योग दिनाच्या हार्दिक शुभेच्छा!",
    },
    (7, 1): {
        "en": "Happy Doctors' Day!",
        "hi": "राष्ट्रीय चिकित्सक दिवस की हार्दिक शुभकामनाएं!",
        "mr": "राष्ट्रीय डॉक्टर दिनाच्या हार्दिक शुभेच्छा!",
    },
    (8, 15): {
        "en": "Happy Independence Day!",
        "hi": "स्वतंत्रता दिवस की हार्दिक शुभकामनाएं!",
        "mr": "स्वातंत्र्य दिनाच्या हार्दिक शुभेच्छा!",
    },
    (9, 5): {
        "en": "Happy Teachers' Day!",
        "hi": "शिक्षक दिवस की हार्दिक शुभकामनाएं!",
        "mr": "शिक्षक दिनाच्या हार्दिक शुभेच्छा!",
    },
    (10, 2): {
        "en": "Remembering Mahatma Gandhi on Gandhi Jayanti.",
        "hi": "गांधी जयंती पर सादर नमन!",
        "mr": "गांधी जयंतीनिमित्त विनम्र अभिवादन!",
    },
    (12, 25): {
        "en": "Merry Christmas!",
        "hi": "क्रिसमस की हार्दिक शुभकामनाएं!",
        "mr": "नाताळच्या हार्दिक शुभेच्छा!",
    },
}

_FESTIVAL_GREETINGS = (
    (("diwali", "deepavali"), {"en": "Happy Diwali!", "hi": "दीपावली की हार्दिक शुभकामनाएं!", "mr": "दिवाळीच्या हार्दिक शुभेच्छा!"}),
    (("holi",), {"en": "Happy Holi!", "hi": "होली की हार्दिक शुभकामनाएं!", "mr": "होळीच्या हार्दिक शुभेच्छा!"}),
    (("dussehra", "vijayadashami", "dasara"), {"en": "Happy Dussehra!", "hi": "दशहरा की हार्दिक शुभकामनाएं!", "mr": "दसऱ्याच्या हार्दिक शुभेच्छा!"}),
    (("ganesh",), {"en": "Happy Ganesh Chaturthi!", "hi": "गणेश चतुर्थी की हार्दिक शुभकामनाएं!", "mr": "गणेश चतुर्थीच्या हार्दिक शुभेच्छा!"}),
    (("navratri",), {"en": "Happy Navratri!", "hi": "नवरात्रि की हार्दिक शुभकामनाएं!", "mr": "नवरात्रीच्या हार्दिक शुभेच्छा!"}),
    (("sankranti", "pongal"), {"en": "Happy Makar Sankranti!", "hi": "मकर संक्रांति की हार्दिक शुभकामनाएं!", "mr": "मकर संक्रांतीच्या हार्दिक शुभेच्छा!"}),
    (("raksha bandhan", "rakhi"), {"en": "Happy Raksha Bandhan!", "hi": "रक्षाबंधन की हार्दिक शुभकामनाएं!", "mr": "रक्षाबंधनाच्या हार्दिक शुभेच्छा!"}),
    (("janmashtami",), {"en": "Happy Janmashtami!", "hi": "जन्माष्टमी की हार्दिक शुभकामनाएं!", "mr": "जन्माष्टमीच्या हार्दिक शुभेच्छा!"}),
    (("shivratri",), {"en": "Happy Mahashivratri!", "hi": "महाशिवरात्रि की हार्दिक शुभकामनाएं!", "mr": "महाशिवरात्रीच्या हार्दिक शुभेच्छा!"}),
    (("gudi padwa", "ugadi"), {"en": "Happy Gudi Padwa!", "hi": "गुड़ी पड़वा की हार्दिक शुभकामनाएं!", "mr": "गुढीपाडव्याच्या हार्दिक शुभेच्छा!"}),
    (("ashadhi", "ekadashi", "pandharpur"), {"en": "Happy Ashadhi Ekadashi!", "hi": "आषाढ़ी एकादशी की हार्दिक शुभकामनाएं!", "mr": "आषाढी एकादशीच्या हार्दिक शुभेच्छा! विठ्ठल विठ्ठल!"}),
    (("nag panchami", "nagpanchami"), {"en": "Happy Nag Panchami!", "hi": "नाग पंचमी की हार्दिक शुभकामनाएं!", "mr": "नागपंचमीच्या हार्दिक शुभेच्छा!"}),
    (("bail pola", "pola"), {"en": "Happy Bail Pola!", "hi": "बैल पोला की हार्दिक शुभकामनाएं!", "mr": "बैलपोळ्याच्या हार्दिक शुभेच्छा!"}),
    (("narali purnima", "narali"), {"en": "Happy Narali Purnima!", "hi": "नारली पूर्णिमा की हार्दिक शुभकामनाएं!", "mr": "नारळी पौर्णिमेच्या हार्दिक शुभेच्छा!"}),
    (("kojagiri", "sharad purnima"), {"en": "Happy Kojagiri Purnima!", "hi": "कोजागरी पूर्णिमा की हार्दिक शुभकामनाएं!", "mr": "कोजागिरी पौर्णिमेच्या हार्दिक शुभेच्छा!"}),
    (("ram navami", "ramnavami"), {"en": "Happy Ram Navami!", "hi": "राम नवमी की हार्दिक शुभकामनाएं!", "mr": "रामनवमीच्या हार्दिक शुभेच्छा!"}),
    (("hanuman jayanti",), {"en": "Happy Hanuman Jayanti!", "hi": "हनुमान जयंती की हार्दिक शुभकामनाएं!", "mr": "हनुमान जयंतीच्या हार्दिक शुभेच्छा!"}),
    (("maharashtra day", "maharashtra din"), _SPECIAL_DAYS[(5, 1)]),
    (("shiv jayanti", "shivaji"), _SPECIAL_DAYS[(2, 19)]),
    (("ambedkar",), _SPECIAL_DAYS[(4, 14)]),
    (("republic day",), _SPECIAL_DAYS[(1, 26)]),
    (("independence day",), _SPECIAL_DAYS[(8, 15)]),
    (("christmas",), _SPECIAL_DAYS[(12, 25)]),
    (("new year",), _SPECIAL_DAYS[(1, 1)]),
)


def clean_speaker_name(name):
    """Normalize an employee name so built-in TTS pronounces it cleanly."""
    s = (name or "").strip()
    s = re.sub(r"\bDr\.?\b", "Doctor", s, flags=re.IGNORECASE)
    s = re.sub(r"\bMr\.?\b", "Mister", s, flags=re.IGNORECASE)
    s = re.sub(r"\bMrs\.?\b", "Misses", s, flags=re.IGNORECASE)
    s = re.sub(r"\bMs\.?\b", "Miss", s, flags=re.IGNORECASE)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip() or "Employee"


def _format_speaker_phrase(kind, name, settings=None, lang=None, use_custom=True):
    if settings is None:
        from .models import SystemSetting
        settings = SystemSetting.get()
    lang = (lang or getattr(settings, "speaker_language", "en") or "en").strip()
    tpl_field = {
        "welcome": "speaker_welcome_template",
        "late": "speaker_late_template",
        "goodbye": "speaker_goodbye_template",
    }[kind]
    custom = (getattr(settings, tpl_field, "") or "").strip() if use_custom else ""
    template = custom or _DEFAULT_TEMPLATES.get(lang, _DEFAULT_TEMPLATES["en"])[kind]
    return template.replace("{name}", name)


def _append_greeting(phrase, greeting):
    if not greeting:
        return phrase
    return f"{phrase}. {greeting}" if not phrase.endswith((".", "!", "।")) else f"{phrase} {greeting}"


def get_day_greeting(d, lang="en"):
    """Return a holiday or special-day greeting for date `d` in `lang`, or '' if none."""
    from attendance.models import Holiday

    lang = lang if lang in _DEFAULT_TEMPLATES else "en"
    holiday = Holiday.objects.filter(date=d).first()
    if holiday and holiday.name:
        lower_name = holiday.name.lower()
        for keywords, greetings in _FESTIVAL_GREETINGS:
            if any(kw in lower_name for kw in keywords):
                return greetings.get(lang, greetings["en"])
        clean_name = holiday.name.strip()
        if lang == "hi":
            return f"{clean_name} की हार्दिक शुभकामनाएं!"
        if lang == "mr":
            return f"{clean_name} च्या हार्दिक शुभेच्छा!"
        return f"Happy {clean_name}!"

    special = _SPECIAL_DAYS.get((d.month, d.day))
    if special:
        return special.get(lang, special["en"])
    return ""


def build_punch_announcement(employee, punch_time, punch_state=0, settings=None):
    """Return the spoken phrase for an employee punch (Welcome / You are late / Goodbye + Birthday / Holiday)."""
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

    lang = (getattr(settings, "speaker_language", "en") or "en").strip()
    phrase = _format_speaker_phrase(kind, name, settings=settings)
    if _matches_month_day(getattr(employee, "birthday", None), d):
        bday_wish = _DEFAULT_TEMPLATES.get(lang, _DEFAULT_TEMPLATES["en"])["birthday"]
        phrase = _append_greeting(phrase, bday_wish)
    day_wish = get_day_greeting(d, lang=lang)
    if day_wish:
        phrase = _append_greeting(phrase, day_wish)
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


def _tts_cache_dir():
    base = getattr(django_settings, "VAR_DIR", None)
    cache_dir = Path(base) / "tts_cache" if base else Path(tempfile.gettempdir()) / "bioattend_tts_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _synthesize_neural_mp3(text, lang="en"):
    """Return path to a cached MP3 for (lang, text) using edge-tts, or None on failure."""
    voice = _NEURAL_VOICE_MAP.get(lang, _NEURAL_VOICE_MAP["en"])
    key = hashlib.sha256(f"{voice}\0{text}".encode("utf-8")).hexdigest()[:24]
    cache_path = _tts_cache_dir() / f"{key}.mp3"
    if cache_path.is_file() and cache_path.stat().st_size > 0:
        return cache_path

    try:
        import edge_tts
    except ImportError:
        logger.debug("edge-tts not installed; falling back to OS TTS")
        return None

    tmp_path = cache_path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}.mp3")
    try:
        edge_tts.Communicate(text, voice).save_sync(str(tmp_path))
        if tmp_path.is_file() and tmp_path.stat().st_size > 0:
            os.replace(tmp_path, cache_path)
            return cache_path
    except Exception:
        logger.debug("edge-tts synthesis failed for voice=%s", voice, exc_info=True)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return None


def _windows_mp3_script():
    """Return a PowerShell script that plays $env:BIOATTEND_AUDIO_PATH silently via winmm.dll MCI."""
    return (
        "Add-Type -TypeDefinition '"
        "using System.Runtime.InteropServices;"
        "using System.Text;"
        "public class BioAttendMci {"
        "  [DllImport(\"winmm.dll\", CharSet = CharSet.Unicode)]"
        "  public static extern int mciSendString(string cmd, StringBuilder ret, int retLen, System.IntPtr cb);"
        "}'; "
        "$p = $env:BIOATTEND_AUDIO_PATH; "
        "$err = [BioAttendMci]::mciSendString(\"open `\"$p`\" type mpegvideo alias bioattend_tts\", $null, 0, [IntPtr]::Zero); "
        "if ($err -ne 0) { exit $err }; "
        "try { "
        "  $err = [BioAttendMci]::mciSendString('play bioattend_tts wait', $null, 0, [IntPtr]::Zero); "
        "  if ($err -ne 0) { exit $err } "
        "} finally { "
        "  [BioAttendMci]::mciSendString('close bioattend_tts', $null, 0, [IntPtr]::Zero) | Out-Null "
        "}"
    )


def _play_audio_file(path):
    """Play an MP3 audio file synchronously on the local server speaker."""
    try:
        if sys.platform == "win32":
            env = dict(os.environ, BIOATTEND_AUDIO_PATH=str(path))
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", _windows_mp3_script()],
                env=env, timeout=25, check=False, creationflags=creationflags,
                capture_output=True, text=True,
            )
            return proc.returncode == 0
        if sys.platform == "darwin":
            proc = subprocess.run(
                ["afplay", str(path)], timeout=25, check=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return proc.returncode == 0
    except Exception:
        logger.debug("Audio playback failed for %s", path, exc_info=True)
    return False


def _speak_os_fallback(text, lang="en"):
    """Speak `text` synchronously using the OS built-in offline TTS engine."""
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


def speak_text(text, lang="en"):
    """Speak `text` synchronously using cached neural TTS (edge-tts), falling back to OS TTS."""
    if not text or "test" in sys.argv:
        return False
    mp3_path = _synthesize_neural_mp3(text, lang=lang)
    if mp3_path and _play_audio_file(mp3_path):
        return True
    return _speak_os_fallback(text, lang=lang)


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
