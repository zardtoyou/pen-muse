#!/usr/bin/env python3
"""Pen bridge: iFlytek pen <-> Muse brain, via local Magpie gateway.
Endpoints: GET /health, POST /talk {text, talk_id} -> {content, model},
POST /tts {text} -> audio/wav (macOS say, Sin-ji Cantonese),
POST /asr_raw (wav bytes) -> {text},
POST /coach_chunk (wav bytes) -> text PLAY|NONE; when PLAY, the reply
audio is written to ~/pen-bridge/coach_reply.wav for the pen to fetch
from the :18766 file server. Coach mode: wake word -> voice conversation."""
import json, subprocess, tempfile, os, time, wave, io, array
import urllib.request
import difflib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GW = os.environ.get("PEN_GW", "http://127.0.0.1:3425/v1/chat/completions")  # 你的 OpenAI 兼容網關
# Brain chain (2026-11-14 rework): agentrouter/gpt-5.6-sol content-blocks
# Korean-teaching prompts outright (probed 2026-11-14), so every reply used
# to fall through to the lite model. deepseek-v4.1-flash probed fastest
# (2.3s) with accurate, natural Cantonese; lite stays as fallback.
_m = os.environ.get("PEN_MODELS", "auto/deepseek-v4.1-flash,auto/gemini-3.5-flash-lite,auto/gemini-3.6-flash")
MODELS = [x.strip() for x in _m.split(",") if x.strip()]  # 腦鏈：排第一的優先，死了自動跌落下一個
SYSTEM = ("你係 muse，用戶嘅個人 AI 助手，而家住喺佢支訊飛翻譯筆入面，"
          "經支筆嘅咪同喇叭同佢講嘢。回覆用繁體港式書面粵語，口語、简短，"
          "一至三句講完，因為答案會讀出嚟俾佢聽。唔好用列表、唔好用標題。")
COACH_SYSTEM = ("你係 muse，user 嘅教練，而家經支翻譯筆同佢做緊實時語音對話。"
          "你要像一個好教練咁：直接、具體、鼓勵，push 佢向前行。"
          "用戶而家學緊韓語，目標係讀得明、講得出日常句子。"
          "用繁體港式書面粵語，口語簡短，一至三句，因為答案會讀出嚟俾佢聽。"
          "唔好用列表、唔好用標題。")
KOREAN_ADDENDUM = ("而家上緊韓語課，教材係用戶提供嘅句庫（bank.json），按順序一句一句教，唔好跳句，唔好自己作新句頂替教材。"
          "基本功（打招呼 안녕하세요、多謝 감사합니다、自我介紹 저는 학생이에요）佢已經學過，唔使重教，除非佢要求。"
          "唔好將認字聽到嘅亂碼（例如「咳咳」「（끝）」）引返出嚟，更加唔好讀返俾佢聽；聽唔清就簡單講聽唔清。"
          "教法：每次只教一句。韓文句必須獨立成行、嗰行只准有韓文，唔好同粵語解説黐埋同一行（支筆會用韓國聲讀嗰行）。"
          "之後用一至兩句粵語，照書入面嘅中文翻譯講返意思，再俾一個讀音貼士，最後叫佢跟讀一次。"
          "佢跟讀完（系統會喺佢句嘢前面標明係跟讀、同埋認字聽到嘅版本），先俾一句具體回饋（邊個音接近、邊個音要改），先教下一句。"
          "間房有電視聲，認字有時會認到唔關事嘅字甚至作字出嚟；遇到聽唔清或者唔連貫嘅輸入，當背景聲忽略，溫和講句嗰句聽唔清、帶返入課就得，唔好估佢喺度睇電視或者做緊其他嘢，唔好鬧佢。")

BANK_PATH = os.path.expanduser("~/pen-bridge/bank.json")
STATE_PATH = os.path.expanduser("~/pen-bridge/course_state.json")
try:
    with open(BANK_PATH, encoding="utf-8") as f:
        BANK = json.load(f)
except Exception:
    BANK = []
try:
    with open(STATE_PATH, encoding="utf-8") as f:
        STATE = json.load(f)
except Exception:
    STATE = {"idx": 0}

def save_state():
    try:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(STATE, f)
    except Exception:
        pass

def book_block():
    if not BANK:
        return ""
    i = STATE.get("idx", 0)
    if i >= len(BANK):
        return "\n【教材進度】句庫已經教晒，恭喜佢完成成本書，之後自由對話。"
    cur = BANK[i]
    s = f"\n【教材進度】第 {i + 1}/{len(BANK)} 句。現行句：{cur['ko']}（書中譯：{cur['zh']}）"
    if i + 1 < len(BANK):
        nxt = BANK[i + 1]
        s += f"；下一句：{nxt['ko']}（書中譯：{nxt['zh']}）"
    s += "。今次教現行句；佢跟讀完或者講繼續，先好教下一句。"
    return s

def track_progress(reply):
    """Advance the persisted course pointer when a reply teaches a later
    bank sentence; remember the taught sentence as the expected follow-read."""
    if not BANK:
        return
    best = -1
    for j, it in enumerate(BANK):
        if it["ko"] in reply:
            best = j
    if best >= 0:
        coach["expect_ko"] = BANK[best]["ko"]
        coach["await_read"] = True
        if best > STATE.get("idx", 0):
            STATE["idx"] = best
            save_state()
            coachlog(f"course advance -> idx {best}")
REPLY_PATH = os.path.expanduser("~/pen-bridge/coach_reply.wav")
COACH_LOG = os.path.expanduser("~/pen-bridge/coach.log")
history = {}  # talk_id -> [msgs]

def coachlog(msg):
    try:
        with open(COACH_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass

def ask(text, talk_id, system=SYSTEM):
    msgs = history.setdefault(talk_id or "default", [])
    msgs.append({"role": "user", "content": text})
    payload_msgs = [{"role": "system", "content": system}] + msgs[-10:]
    last_err = None
    for model in MODELS:
        body = json.dumps({"model": model, "messages": payload_msgs,
                           "max_tokens": 900}).encode()
        req = urllib.request.Request(GW, data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.loads(r.read())
            content = d["choices"][0]["message"].get("content")
            if content and content.strip():
                msgs.append({"role": "assistant", "content": content})
                del msgs[:-10]
                return content.strip(), model
            last_err = "empty content from " + model
        except Exception as e:
            last_err = f"{model}: {e}"
    raise RuntimeError(last_err or "all models failed")

# --- TTS speed 0.8x (user: 0.9x set 2026-11-14 00:5x; "不能慢點說話嗎"
# -> 0.8x same day 02:04) --------------------------------------------------
# Calibrated on the Mac 2026-11-14, fixed test sentences, durations measured
# through the say -> afconvert pipeline:
#   Sinji: default 8.879s; -r 200 -> 7.909s => equivalent default ~178.2 wpm
#   Yuna:  default 6.713s; -r 200 -> 5.988s => equivalent default ~178.4 wpm
# macOS `say` quantises sub-default rates into coarse duration steps
# (measured, same steps for both voices):
#   -r 155..175 -> x1.000, -r 110..150 -> x1.100, -r 80..100 -> x1.199.
# True 0.8x needs duration x1.25: -r 90 (inside the x1.199 bucket for both
# voices) plus a PCM residual stretch of 1.25/1.199 ~= 1.0425 (a ~4% resample;
# slight pitch drop, acceptable). Previous 0.9x used -r 130 + 1.0103 = x1.111.
SPEED = 0.8
SAY_RATES = {"Sinji": 90, "Yuna": 90}
RESID_STRETCH = 1.0425

def _stretch_wav(data, factor):
    """Resample 16-bit PCM WAV by `factor` (>1 = longer/slower)."""
    if factor == 1.0:
        return data
    with wave.open(io.BytesIO(data), "rb") as w:
        params = w.getparams()
        raw = w.readframes(w.getnframes())
    ch = params.nchannels
    a = array.array("h"); a.frombytes(raw)
    nframes = len(a) // ch
    out_len = int(nframes * factor)
    out = array.array("h", bytes(2 * out_len * ch))
    for i in range(out_len):
        pos = i / factor
        j = int(pos)
        if j >= nframes - 1:
            base = (nframes - 1) * ch
            for c in range(ch):
                out[i * ch + c] = a[base + c]
        else:
            frac = pos - j
            for c in range(ch):
                v0 = a[j * ch + c]; v1 = a[(j + 1) * ch + c]
                out[i * ch + c] = int(v0 + (v1 - v0) * frac)
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setparams(params)
        w.writeframes(out.tobytes())
    return bio.getvalue()

def tts_wav(text, voice="Sinji"):
    with tempfile.TemporaryDirectory() as td:
        aiff = os.path.join(td, "o.aiff"); wav = os.path.join(td, "o.wav")
        cmd = ["say", "-v", voice, "-o", aiff]
        rate = SAY_RATES.get(voice)
        if rate:
            cmd += ["-r", str(rate)]
        cmd.append(text)
        subprocess.run(cmd, check=True, timeout=30)
        subprocess.run(["afconvert", aiff, wav, "-d", "LEI16@22050"],
                       check=True, timeout=30)
        with open(wav, "rb") as f:
            data = f.read()
    return _stretch_wav(data, RESID_STRETCH)


import re as _re
def _has_hangul(s):
    return any('\uac00' <= c <= '\ud7a3' or '\u1100' <= c <= '\u11ff' for c in s)

def tts_speak(text):
    """Speak a reply: lines containing Hangul go to the Korean voice,
    everything else to Sinji; segment WAVs are concatenated."""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if not any(_has_hangul(ln) for ln in lines):
        return tts_wav(text)
    pcm_parts = []
    params = None
    for ln in lines:
        voice = "Yuna" if _has_hangul(ln) else "Sinji"
        try:
            data = tts_wav(ln, voice=voice)
        except Exception:
            data = tts_wav(ln)
        with wave.open(io.BytesIO(data), "rb") as w:
            if params is None:
                params = w.getparams()
            pcm_parts.append(w.readframes(w.getnframes()))
            pcm_parts.append(b"\x00" * int(params.framerate * 0.25) * params.sampwidth)
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setparams(params)
        w.writeframes(b"".join(pcm_parts))
    return bio.getvalue()

def asr_wav(data, prompt=None, model_name="ggml-base.bin", lang="zh"):
    model = os.path.expanduser("~/pen-bridge/models/" + model_name)
    exe = "/opt/homebrew/bin/whisper-cli"
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "in.wav"); base = os.path.join(td, "out")
        with open(wav, "wb") as f:
            f.write(data)
        args = [exe, "-m", model, "-f", wav, "-l", lang,
                "-otxt", "-of", base, "-np"]
        if prompt:
            args += ["--prompt", prompt]
        subprocess.run(args,
                       check=True, timeout=120,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(base + ".txt", encoding="utf-8") as f:
            return f.read().strip()

# ---------- coach mode ----------
WAKE_TOKENS = ["muse", "buse", "miuse", "繆斯", "缪斯", "苗斯", "繆思", "繆", "m u", "明星", "明思"]
WAKE_GATE_RMS = 1200       # wait mode: chunks quieter than this skip ASR entirely (room TV sits ~600-800; user's voice is 2000+)
SILENCE_RMS = 900          # active mode: below this counts as silence (room TV sits ~600-800)
MAX_BUF_SECONDS = 12
coach = {"mode": "wait", "deadline": 0.0, "buf": bytearray(), "ack_wav": None,
         "last_heard": "", "last_reply": "", "seq": 0, "expect_ko": "",
         "await_read": False}

def pcm_from_wav(data):
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.readframes(w.getnframes())

def wav_from_pcm(pcm, rate=16000):
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(bytes(pcm))
    return bio.getvalue()

def rms_of(pcm):
    if len(pcm) < 2:
        return 0
    a = array.array("h"); a.frombytes(pcm[:len(pcm) // 2 * 2])
    if not a:
        return 0
    return int((sum(int(x) * x for x in a) / len(a)) ** 0.5)

def is_wake(text):
    t = text.strip().lower()
    if not t:
        return False
    if t in ("mu", "mu.", "mu，", "mu。"):
        return True
    return any(tok in t for tok in WAKE_TOKENS)

def coach_play(text, speak=None):
    data = tts_speak(speak if speak is not None else text)
    with open(REPLY_PATH, "wb") as f:
        f.write(data)
    coach["last_reply"] = text
    coach["seq"] += 1
    return "PLAY"

# --- deterministic lesson teaching (2026-11-14) ----------------------------
# user's complaint: the coach "淨係讀，冇教" -- left to free-form, the LLM
# (flash-lite especially) reads the Korean line and skips the meaning and
# vocab. Teaching turns are therefore scripted here: fixed lines, book
# translation verbatim, cached per-sentence vocab/tip. The LLM only
# generates the vocab/tip ONCE per sentence and handles questions/free chat.
VOCAB_PATH = os.path.expanduser("~/pen-bridge/vocab_cache.json")
try:
    with open(VOCAB_PATH, encoding="utf-8") as f:
        VOCAB_CACHE = json.load(f)
except Exception:
    VOCAB_CACHE = {}

def bank_index(ko):
    for j, it in enumerate(BANK):
        if it["ko"] == ko:
            return j
    return STATE.get("idx", 0)

def _after_colon(ln):
    for sep in ("：", ":"):
        if sep in ln:
            return ln.split(sep, 1)[1].strip()
    return ""

def vocab_tip(idx):
    """Per-sentence vocab + pronunciation tip, generated once, then cached
    to vocab_cache.json. On failure: default tip, vocab left empty."""
    key = str(idx)
    if key in VOCAB_CACHE:
        return VOCAB_CACHE[key]
    out = {"vocab": "", "tip": "慢慢讀，留意尾音同停頓，唔使急。"}
    if 0 <= idx < len(BANK):
        it = BANK[idx]
        try:
            prompt = (f"韓文句：{it['ko']}\n中文譯：{it['zh']}\n"
                      "俾呢句嘅生字同發音貼士，嚴格照呢個格式出兩行，唔好加其他嘢：\n"
                      "生字：韓文詞=粵語意思、韓文詞=粵語意思（2至3個）\n"
                      "貼士：一句粵語發音貼士")
            content, _model = ask(prompt, "vocab",
                                  system="你係韓語老師，用繁體港式粵語，簡潔，唔好加解釋。")
            for ln in content.split("\n"):
                ln = ln.strip()
                if ln.startswith("生字"):
                    v = _after_colon(ln)
                    if v:
                        out["vocab"] = v[:60]
                elif ln.startswith("貼士"):
                    t = _after_colon(ln)
                    if t:
                        out["tip"] = t[:50]
        except Exception as e:
            coachlog(f"vocab_tip gen fail idx={idx}: {e}")
    VOCAB_CACHE[key] = out
    try:
        with open(VOCAB_PATH, "w", encoding="utf-8") as f:
            json.dump(VOCAB_CACHE, f, ensure_ascii=False)
    except Exception:
        pass
    return out

READ_REPEATS = 3  # user 2026-11-14: each taught sentence is read 3x aloud

def teach(idx, feedback=None):
    """One scripted teaching turn: [feedback] / Korean line / book meaning /
    vocab / tip / 跟我讀一次. Sets course state and speaks via coach_play."""
    if not BANK:
        return "NONE"
    if idx >= len(BANK):
        coach["expect_ko"] = ""
        coach["await_read"] = False
        done = "句庫已經教晒啦，你完成咗成本書，好叻！之後我哋自由傾偈。"
        coachlog(f"teach idx={idx} -> course complete")
        return coach_play((feedback + "\n" + done) if feedback else done)
    it = BANK[idx]
    vt = vocab_tip(idx)
    tail = [f"意思：{it['zh']}"]
    if vt.get("vocab"):
        tail.append(f"生字：{vt['vocab']}")
    tail.append(f"貼士：{vt['tip']}")
    tail.append("跟我讀一次。")
    head = [feedback] if feedback else []
    # user 2026-11-14: "設置一句讀三次" -- the Korean sentence is SPOKEN
    # three times (listen x3 before her turn); the screen still shows it
    # once. Meaning/vocab/tip are spoken once.
    text_out = "\n".join(head + [it["ko"]] + tail)
    speak_out = "\n".join(head + [it["ko"]] * READ_REPEATS + tail)
    STATE["idx"] = idx
    save_state()
    coach["expect_ko"] = it["ko"]
    coach["await_read"] = True
    coachlog(f"teach idx={idx}: [{text_out}]")
    try:
        return coach_play(text_out, speak=speak_out)
    except Exception as e:
        coachlog(f"tts fail: {e}")
        return "NONE"

def peak_rms(pcm, win=8000):
    a = array.array("h")
    a.frombytes(pcm[:len(pcm) // 2 * 2])
    best = 0
    for i in range(0, len(a), win):
        seg = a[i:i + win]
        if seg:
            r = int((sum(x * x for x in seg) / len(seg)) ** 0.5)
            if r > best:
                best = r
    return best

def process_utterance(utterance):
    """ASR a buffered utterance, ask the coach, speak the reply."""
    peak = peak_rms(utterance)
    coachlog(f"utterance peak_rms={peak}")
    try:
        # keep the raw audio so ASR variants can be A/B-tested offline
        udir = os.path.expanduser("~/pen-bridge/utts")
        os.makedirs(udir, exist_ok=True)
        with open(os.path.join(udir, f"utt-{int(time.time())}.wav"), "wb") as f:
            f.write(wav_from_pcm(utterance))
    except Exception:
        pass
    try:
        text = asr_wav(wav_from_pcm(utterance), model_name="ggml-small.bin")
    except Exception as e:
        coachlog(f"asr fail: {e}")
        return "NONE"
    coachlog(f"utterance asr=[{text}]")
    if not text:
        return "NONE"
    # TV / ambient-media noise gate (2026-11-14): living-room TV, phone ads
    # and burnt-in subtitles get ASR'd loudly and used to be mistaken for
    # follow-read attempts; never treat them as speech acts, however loud.
    if any(k in text for k in ("字幕", "豆包", "廣告", "訂閱", "구독",
                                "謝謝觀看", "感謝收看", "歡迎收看",
                                "明報", "MING PAO")):
        coachlog(f"tv noise skip: [{text}]")
        return "NONE"
    coach["last_heard"] = text
    ask_text = text
    expect = coach.get("expect_ko") or ""
    ratio = None
    ko_text = ""
    if expect:
        # she may be follow-reading the last taught Korean sentence:
        # hear it again with the Korean recogniser and compare
        try:
            ko_text = asr_wav(wav_from_pcm(utterance),
                              model_name="ggml-small.bin", lang="ko")
        except Exception:
            ko_text = ""
        if ko_text:
            coachlog(f"utterance asr-ko=[{ko_text}] expect=[{expect}]")
            strip = lambda s: "".join(c for c in s if c.isalnum())
            ratio = difflib.SequenceMatcher(
                None, strip(ko_text), strip(expect)).ratio()
            coachlog(f"follow-read ratio={ratio:.2f}")
            if ratio >= 0.4:
                ask_text = f"（跟讀：目標句「{expect}」，認字聽到「{ko_text}」）"
            elif ratio >= 0.22:
                ask_text = (f"（應該係跟讀緊「{expect}」，認字唔多清："
                            f"韓語認字「{ko_text}」、中文認字「{text}」）")
    if any(k in text for k in ("唔使啦", "收聲", "拜拜", "唔該停", "停啦")):
        coach["mode"] = "wait"
        coach["expect_ko"] = ""
        coach["await_read"] = False
        coachlog("stop word -> wait")
        return coach_play("好，我收聲先。隨時叫我。")
    # --- deterministic lesson routing (2026-11-14) ------------------------
    # Lesson commands and follow-read attempts are handled by teach()
    # scripts, not the LLM. Questions and free chat fall through to ask().
    exp_idx = bank_index(expect) if expect else STATE.get("idx", 0)
    if len(text) <= 10 and ("開始" in text or "開啟" in text):
        coachlog(f"start command -> teach({STATE.get('idx', 0)})")
        return teach(STATE.get("idx", 0))
    if any(k in text for k in ("繼續", "下一句", "下一課", "跳過")):
        coachlog(f"advance command -> teach({exp_idx + 1})")
        return teach(exp_idx + 1)
    if any(k in text for k in ("再講", "講多次", "慢啲", "點讀")):
        coachlog(f"repeat command -> teach({exp_idx})")
        return teach(exp_idx)
    QUESTION_WORDS = ("咩意思", "點解", "點讀", "唔明", "再講", "講多次",
                      "慢啲", "意思", "點樣")
    if coach.get("await_read") and peak >= 2300 \
            and not any(k in text for k in QUESTION_WORDS):
        # TV guard (2026-11-14): a loud burst whose Korean recogniser heard
        # essentially no Hangul (TV outro heard as "(끝)", ratio 0.00) is
        # background, not her attempt -- do not consume the turn or advance
        # the lesson for the television. Her real attempts, however poor,
        # always come back as full Hangul strings.
        hangul = sum(1 for c in ko_text if "\uac00" <= c <= "\ud7a3")
        if ratio is not None and ratio < 0.10 and hangul < 2:
            coachlog(f"await-read guard: loud non-Korean burst as bg: "
                     f"[{text}] ko=[{ko_text}] ratio={ratio:.2f}")
            return "NONE"
        # a loud, non-question utterance right after a lesson counts as her
        # follow-read attempt (ASR cannot judge beginner Korean reliably);
        # grade by the ko-ASR ratio when we have one, else just encourage
        coach["await_read"] = False
        if ratio is not None and ratio >= 0.4:
            fb = "讀得好好，發音好接近，叻！"
        elif ratio is not None and ratio >= 0.22:
            fb = "唔錯，已經讀到個形，繼續保持。"
        else:
            fb = "唔緊要，第一次讀係咁上下，慢慢嚟。"
        coachlog(f"attempt consumed (ratio={ratio}) -> teach({exp_idx + 1}) with feedback")
        return teach(exp_idx + 1, feedback=fb)
    if expect and ask_text == text and len(text) > 4:
        KEYWORDS = ("開始", "繼續", "下一句", "下一課", "咩意思", "點讀", "點解",
                    "再講", "講多次", "唔明", "唔識", "慢啲", "大聲", "細聲",
                    "意思", "點解", "好難", "得啦", "識啦")
        if not any(k in text for k in KEYWORDS):
            coachlog(f"bg skip (mid-lesson, not follow-read): [{text}]")
            return "NONE"
    try:
        content, model = ask(ask_text, "coach", COACH_SYSTEM + KOREAN_ADDENDUM + book_block())
    except Exception as e:
        coachlog(f"ask fail: {e}")
        return coach_play("唔好意思，我暫時連唔到個腦，陣間再叫我。")
    coachlog(f"reply via {model}: [{content}]")
    track_progress(content)
    try:
        return coach_play(content)
    except Exception as e:
        coachlog(f"tts fail: {e}")
        return "NONE"

def coach_chunk(data):
    """Returns 'PLAY' or 'NONE'."""
    try:
        pcm = pcm_from_wav(data)
    except Exception as e:
        coachlog(f"bad wav: {e}")
        return "NONE"
    r = rms_of(pcm)
    now = time.time()
    if coach["mode"] == "wait":
        if r < WAKE_GATE_RMS:
            return "NONE"
        try:
            text = asr_wav(data)
        except Exception as e:
            coachlog(f"asr fail: {e}")
            return "NONE"
        coachlog(f"wait chunk rms={r} asr=[{text}]")
        if not is_wake(text) and r > 2000:
            # loud chunk (a person addressing the pen, not TV): retry ASR
            # with a wake-word prompt bias before giving up on it
            try:
                text2 = asr_wav(data, prompt="Muse 繆斯 缪斯 Muse", model_name="ggml-small.bin")
                coachlog(f"wake retry rms={r} asr2=[{text2}]")
                if is_wake(text2):
                    text = text2
            except Exception as e:
                coachlog(f"wake retry fail: {e}")
        if is_wake(text):
            coach["mode"] = "active"; coach["deadline"] = now + 180
            coach["buf"] = bytearray()
            coachlog("WAKE -> active")
            if coach["ack_wav"] is None:
                coach["ack_wav"] = tts_wav("係，我喺度，講啦。")
            with open(REPLY_PATH, "wb") as f:
                f.write(coach["ack_wav"])
            coach["last_reply"] = "係，我喺度，講啦。"
            coach["seq"] += 1
            return "PLAY"
        return "NONE"
    # active mode
    if r >= 600:
        coach["deadline"] = now + 180  # any room presence keeps the session alive
    if now > coach["deadline"] and not coach["buf"]:
        coach["mode"] = "wait"
        coachlog("active expired -> wait")
        return "NONE"
    if r >= SILENCE_RMS:
        coach["deadline"] = now + 180
        coach["buf"] += pcm
        coachlog(f"active speech rms={r} buf={len(coach['buf'])}B")
        if len(coach["buf"]) >= 32000 * MAX_BUF_SECONDS:
            utterance = bytes(coach["buf"]); coach["buf"] = bytearray()
            coachlog("buffer cap -> flush utterance")
            return process_utterance(utterance)
        return "NONE"
    # silent chunk
    if not coach["buf"]:
        return "NONE"
    utterance = bytes(coach["buf"]); coach["buf"] = bytearray()
    return process_utterance(utterance)

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def _text(self, code, s):
        b = s.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        self._json(200, {"ok": True}) if self.path == "/health" else self._json(404, {})
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        if self.path == "/asr_raw":
            data = self.rfile.read(n)
            try:
                self._json(200, {"text": asr_wav(data)})
            except Exception as e:
                self._json(502, {"error": str(e)})
            return
        if self.path == "/coach_chunk":
            data = self.rfile.read(n)
            try:
                self._text(200, coach_chunk(data))
            except Exception as e:
                coachlog(f"coach_chunk crash: {e}")
                self._text(200, "NONE")
            return
        if self.path == "/coach_chunk2":
            data = self.rfile.read(n)
            try:
                res = coach_chunk(data)
                self._json(200, {"play": res == "PLAY",
                                 "mode": coach["mode"],
                                 "heard": coach["last_heard"],
                                 "reply": coach["last_reply"],
                                 "seq": coach["seq"]})
            except Exception as e:
                coachlog(f"coach_chunk2 crash: {e}")
                self._json(200, {"play": False, "mode": coach["mode"],
                                 "heard": "", "reply": "",
                                 "seq": coach["seq"]})
            return
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            req = {}
        if self.path == "/talk":
            try:
                content, model = ask(req.get("text", ""), req.get("talk_id"))
                self._json(200, {"content": content, "model": model})
            except Exception as e:
                self._json(502, {"error": str(e)})
        elif self.path == "/tts":
            try:
                data = tts_wav(req.get("text", ""))
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers(); self.wfile.write(data)
            except Exception as e:
                self._json(502, {"error": str(e)})
        else:
            self._json(404, {})

if __name__ == "__main__":
    coachlog("bridge starting (coach mode included)")
    ThreadingHTTPServer(("0.0.0.0", 18765), H).serve_forever()
