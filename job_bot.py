"""Job alert bot -> Telegram. Runs on GitHub Actions every ~5 min.

Freshness (user, 2026-12-04): he wants EVERY new ad, delivered promptly — NOT
a filter. An earlier v2 build dropped jobs older than 30 min; he corrected
that on 2026-12-04 01:46 EET ("مش انه يوقع وظايف لمجرد ان عدي عليها نص ساعه ...
عاوز يجيلي كل الاعلانات بس متجيش متاخر"): the 30-min idea is about delivery
speed (the bot runs every 5 min and must catch jobs fast), not about dropping
jobs it found late. So consider() sends every new matching job; age_min is
only recorded and reported (how many sent jobs were already older than 30 min
when found) so lateness stays visible.
LinkedIn Gulf-remote note: LinkedIn's own f_WT=2 filter is the only remote
signal the bot can see — the public search cards and the guest job page do NOT
contain the workplace type at all (verified 2026-12-04 by reading the real page
HTML), so a job LinkedIn's index calls remote can still be on-site. The
warning note on every Gulf job is the guard."""
import json, os, random, re, sys, time, urllib.parse as up
from datetime import datetime
from pathlib import Path
import requests
from bs4 import BeautifulSoup

KEYWORDS = ["call center", "كول سنتر", "live chat", "لايف شات",
            "customer service", "خدمة عملاء", "customer support", "chat support",
            "chat agent", "خدمة العملاء شات", "دعم عملاء",
            "copywriter", "content writer", "كوبي رايتر", "كاتب محتوى"]
# A job title must contain at least one of these, otherwise it is ignored
RELEVANT = ["call cent", "contact cent", "customer", "live chat", "chat", "support",
            "help desk", "helpdesk", "telesales", "tele-sales",
            "كول", "خدمة", "عملاء", "شات", "اتصال", "دعم",
            "copywriter", "copy writer", "content writer", "كوبي", "كاتب محتوى", "كتابة محتوى"]
# Jooble only: keep jobs located in Cairo, OR remote jobs (from anywhere)
CAIRO = ["cairo", "القاهرة", "new cairo", "nasr city", "maadi", "heliopolis", "shorouk",
         "obour", "sheraton", "mokattam", "rehab", "madinaty", "badr", "5th settlement",
         "fifth settlement", "zamalek", "downtown", "abbassia", "shubra", "helwan",
         "new nozha", "nozha", "ain shams", "manial", "capital",
         "giza", "الجيزة", "mohandessin", "mohandiseen", "المهندسين", "dokki", "الدقي",
         "haram", "الهرم", "agouza", "العجوزة", "faisal", "فيصل", "imbaba", "6th of october",
         "6 october", "sixth of october", "sheikh zayed", "zayed", "smart village"]
OTHER_GOV = ["alexandria", "الإسكندرية", "الاسكندرية", "mansoura", "المنصورة", "tanta", "طنطا",
             "assiut", "أسيوط", "اسيوط", "sohag", "سوهاج", "luxor", "الأقصر", "aswan", "أسوان",
             "hurghada", "الغردقة", "sharm", "شرم", "ismailia", "الإسماعيلية", "suez", "السويس",
             "port said", "بورسعيد", "zagazig", "الزقازيق", "damietta", "دمياط", "minya", "المنيا",
             "fayoum", "الفيوم", "beni suef", "بني سويف", "kafr el", "كفر الشيخ", "damanhour",
             "دمنهور", "10th of ramadan", "العاشر من رمضان", "borg el arab", "برج العرب"]
REMOTE = ["remote", "work from home", "work-from-home", "wfh", "home based", "home-based",
          "anywhere", "worldwide", "عن بعد", "ريموت", "من المنزل", "من البيت"]
# Text that means "fully remote" (used on the description only)
REMOTE_STRONG = ["fully remote", "100% remote", "remote position", "remote role", "remote job",
                 "work from home", "work-from-home", "work from anywhere", "عن بعد", "من المنزل"]
# A remote job is kept only if the ad itself says people from Egypt / anywhere can apply
GLOBAL = ["worldwide", "world wide", "anywhere in the world", "work from anywhere", "work anywhere",
          "international candidates", "any country", "all countries", "emea", "mena", "middle east",
          "north africa", "egypt", "cairo", "arabic", "مصر", "القاهرة", "من أي مكان", "العالم"]
# Remote jobs limited to one country / region -> not useful from Egypt
RESTRICTED = ["united states", "u.s.", " usa", "us only", "us-based", "must reside", "must be located",
              "must live", "time zone", "timezone", "pacific time", "eastern time", "central time",
              "mountain time", "canada", "united kingdom", "uk only", "australia", "europe only",
              "eu only", "right to work", "work authorization", "authorized to work",
              "work authorisation", "citizen", "security clearance",
              "local presence", "must be local", "hybrid", "on-site", "onsite", "on site", "in-office",
              "nationals only", "saudi nationals", "emirati nationals", "gcc nationals", "iqama", "saudization"]
# Skip ads whose title asks for strong English (edit freely)
EXCLUDE = ["fluent english", "excellent english", "german", "french", "b2", "c1", "c2"]

# --- BPO company blocklist (user, 2026-12-08): never send jobs from these
# companies, from ANY source. Matching is on the company field, normalized
# (lowercase, collapsed spaces). A blocked name matches as a whole phrase,
# or by its FIRST word as a whole word — so "Raya Contact Center" also
# blocks a plain "Raya", and "Etisal International" blocks "Etisal".
# TRAP: "etisal" is a WHOLE word only: "Etisalat" (the telecom — Etisalat
# CX Solutions jobs are legit and already in seen.json) must NOT match.
# Single-word names are whole-word only for the same reason ("raya" must
# not match e.g. "Alrayan").
DEFAULT_BLOCKED_COMPANIES = ["Raya Contact Center", "Xceed", "Teleperformance",
                             "Concentrix", "Sutherland", "Majorel", "Webhelp",
                             "Etisal International", "Wasla"]

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
# VM runs have no env token: the bot token lives in Muse's registered
# Telegram connection (custom.telegram) and is resolved per call by its
# helper — it is never stored in a file, env var or log. CHAT (his private
# chat with the bot) is discovered once from getUpdates and kept in a local
# file OUTSIDE the repo: the repo is public, so it must never go into
# seen.json. GitHub runs always have both env vars set, so they are
# unaffected by all of this.
# Absolute path, NOT Path.home(): systemd services run with HOME=/root by
# default, which hid this file from 2026-12-30 to 2027-01-01 — the bot ran
# every 5 min but sent nothing (387 "chat id unknown" warnings).
CHAT_FILE = Path("/home/hatch/workspace/jobbot/.telegram_chat_id")
_TG_HELPER = None


def _tg_api(method, params=None):
    """Call the Telegram Bot API and return the parsed JSON body.
    Direct requests when the env token is set (GitHub Actions); otherwise
    the Muse connector helper, which resolves the token at call time
    (VM runs). Raises on transport errors; Telegram-side errors come back
    as {"ok": false, ...} (direct) or as an exception (helper)."""
    if TOKEN:
        url = f"https://api.telegram.org/bot{TOKEN}/{method}"
        if params is None:
            r = requests.get(url, timeout=20)
        else:
            r = requests.post(url, data=params, timeout=20)
        try:
            return r.json()
        except Exception:
            r.raise_for_status()
            raise
    global _TG_HELPER
    if _TG_HELPER is None:
        sys.path.insert(0, "/home/hatch/workspace/custom-connectors/custom.telegram/bin")
        from telegram_bot import call as _call
        _TG_HELPER = _call
    return _TG_HELPER(method, params or {})


def resolve_chat_id():
    """CHAT from env, else the local file, else discover it from getUpdates
    (the first private chat that messaged the bot) and save it locally.
    Returns "" when it cannot be known yet — callers must then NOT send
    (and must not mark jobs seen), so nothing is lost."""
    global CHAT
    if CHAT:
        return CHAT
    try:
        saved = CHAT_FILE.read_text().strip()
        if saved:
            CHAT = saved
            return CHAT
    except Exception:
        pass
    try:
        res = _tg_api("getUpdates", {"limit": 20})
        for u in res.get("result", []):
            msg = u.get("message") or {}
            chat = msg.get("chat") or {}
            if chat.get("type") == "private" and chat.get("id"):
                CHAT = str(chat["id"])
                try:
                    CHAT_FILE.write_text(CHAT)
                    os.chmod(CHAT_FILE, 0o600)
                except Exception:
                    pass
                print("[info] telegram: discovered chat id, saved locally")
                return CHAT
    except Exception as e:
        print("[warn] telegram chat discovery:", str(e)[:60])
    return ""


SEEN_FILE = Path("seen.json")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept-Language": "ar,en;q=0.8"}


def get(url, **kw):
    time.sleep(0.6)  # be polite, avoid rate limits (was 1.5s: with parallel sources it adds up)
    try:
        from curl_cffi import requests as cr  # looks like a real Chrome browser
        r = cr.get(url, headers=HEADERS, impersonate="chrome", timeout=25)
    except ImportError:
        r = requests.get(url, headers=HEADERS, timeout=25)
    r.raise_for_status()
    return BeautifulSoup(r.text, "html.parser")


def get_json(url, params=None):
    """Same transport as get(), but returns parsed JSON (for JSON APIs)."""
    time.sleep(0.6)
    try:
        from curl_cffi import requests as cr
        r = cr.get(url, params=params, headers=HEADERS, impersonate="chrome", timeout=25)
    except ImportError:
        r = requests.get(url, params=params, headers=HEADERS, timeout=25)
    r.raise_for_status()
    return r.json()


def txt(el):
    return el.get_text(" ", strip=True) if el else ""


# --- age: how old is this posting, in minutes? (telemetry only, NOT a filter) ---
# Parses the relative times job boards print ("20 minutes ago", "قبل ٢٠ دقيقة",
# "منذ 5 أيام") and absolute dates ("26 November 2026"). A date with no time
# is an upper bound: its age is measured from the start of that day. Returns
# None when the text carries no usable time info.
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_AR_MONTHS = {"يناير": 1, "فبراير": 2, "مارس": 3, "أبريل": 4, "ابريل": 4, "مايو": 5,
              "يونيو": 6, "يوليو": 7, "أغسطس": 8, "اغسطس": 8, "سبتمبر": 9, "أكتوبر": 10,
              "اكتوبر": 10, "نوفمبر": 11, "ديسمبر": 12}
_EN_MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}


def _age_from_date(y, mo, d):
    try:
        dt = datetime(y, mo, d)
    except ValueError:
        return None
    return max(0, int((datetime.now() - dt).total_seconds() // 60))


def parse_age_minutes(text):
    if not text:
        return None
    t = str(text).translate(_AR_DIGITS)
    low = t.lower()
    if re.search(r"just now|\bnow\b|الآن|الان", low):
        return 0
    # Arabic duals / bare singulars carry no digit: ساعتين = 2 hours, يومين = 2 days
    for pat, mins in ((r"دقيقتين", 2), (r"ساعتين", 120), (r"يومين", 2880),
                      (r"أسبوعين|اسبوعين", 20160), (r"شهرين", 86400),
                      (r"an? hour ago|قبل ساعة|منذ ساعة", 60),
                      (r"an? day ago|قبل يوم|منذ يوم", 1440),
                      (r"an? minute ago|قبل دقيقة|منذ دقيقة", 1)):
        if re.search(pat, low):
            return mins
    m = re.search(r"(\d+)\s*(minutes?|mins?|دقيقة|دقائق|دقيقه)", low)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*(hours?|hrs?|ساعة|ساعات|ساعه)", low)
    if m:
        return int(m.group(1)) * 60
    m = re.search(r"(\d+)\s*(days?|يوم|أيام|ايام)", low)
    if m:
        return int(m.group(1)) * 1440
    m = re.search(r"(\d+)\s*(weeks?|أسبوع|أسابيع|اسبوع)", low)
    if m:
        return int(m.group(1)) * 10080
    m = re.search(r"(\d+)\s*(months?|شهر|أشهر|اشهر)", low)
    if m:
        return int(m.group(1)) * 43200
    if re.search(r"\btoday\b|اليوم", low):
        now = datetime.now()
        return now.hour * 60 + now.minute
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", t)
    if m and _EN_MONTHS.get(m.group(2).lower()):
        return _age_from_date(int(m.group(3)), _EN_MONTHS[m.group(2).lower()], int(m.group(1)))
    m = re.search(r"(\d{1,2})\s+(\S+)\s+(\d{4})", t)
    if m and _AR_MONTHS.get(m.group(2)):
        return _age_from_date(int(m.group(3)), _AR_MONTHS[m.group(2)], int(m.group(1)))
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?", t)
    if m:
        # Wuzzuf's postedAt: MM/DD/YYYY HH:MM:SS (US format, exact time)
        try:
            dt = datetime(int(m.group(3)), int(m.group(1)), int(m.group(2)),
                          int(m.group(4)), int(m.group(5)))
        except ValueError:
            return None
        return max(0, int((datetime.now() - dt).total_seconds() // 60))
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        return _age_from_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
    if m:
        return _age_from_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def _age_from_card(a, levels=3):
    """Age of the job behind a link, from the text around it (climb up to
    `levels` parents; stop at a long container so another job's time is not
    picked up by mistake)."""
    node = a
    for _ in range(levels):
        node = node.parent
        if node is None:
            break
        text = txt(node)
        if len(text) > 800:
            break
        age = parse_age_minutes(text)
        if age is not None:
            return age
    return None


# NOTE (fixed 2026-12-03): the old plain-requests wuzzuf() is gone — Wuzzuf answers 403
# to requests/curl, even with curl_cffi. Only the browser version below (wuzzuf_b)
# gets through, so that is what runs now.


# Medical keywords that are also searched for REMOTE jobs in Arab countries (work from Egypt)
ARAB_KW_DEFAULT = ["medical claims", "medical approval", "medical scribe",
                   "medical call center", "home care", "medical case management"]
ARAB_COUNTRIES = ["Saudi Arabia", "United Arab Emirates", "Kuwait", "Qatar", "Bahrain", "Oman"]
ARAB_WORDS = ["saudi", "riyadh", "jeddah", "dammam", "khobar", "uae", "emirates", "dubai", "abu dhabi",
              "sharjah", "ajman", "kuwait", "qatar", "doha", "bahrain", "manama", "oman", "muscat",
              "jordan", "amman"]
ARAB_AR = ["السعودية", "الرياض", "جدة", "الإمارات", "دبي", "أبوظبي", "الكويت", "قطر", "الدوحة",
           "البحرين", "عمان", "مسقط", "الأردن"]


def _arab_place(loc):
    """True if the location text names an Arab country/city (whole words, so 'romania' != 'oman')."""
    return (any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", loc) for w in ARAB_WORDS)
            or any(w in loc for w in ARAB_AR))


def _arab_kw():
    return [k for k in KEYWORDS if k in ARAB_KW_DEFAULT]


def _ascii_kw():
    """English keywords (max 20) for sites that are strict about request volume.
    LinkedIn only asks ~8 of these per run now (rotation, see _li_rotate)."""
    return [k for k in KEYWORDS if k.isascii()][:20]



# LinkedIn 429 circuit breaker (per run): one throttled keyword costs up
# to 65 s of retries, so if LinkedIn is throttling this IP, two 429s in a
# row mean stop asking it this run instead of burning ~20 min on 20
# keywords. Jobs are not lost — already-seen jobs are skipped and the
# next run retries.
_LI_429 = [0]


def _li_throttled():
    return _LI_429[0] >= 2


def linkedin_get(url):
    """LinkedIn often answers 429 (too many requests) to GitHub servers: wait and retry."""
    for wait in (0, 20, 45):
        time.sleep(wait)
        try:
            return get(url)
        except Exception as e:
            if "429" not in str(e):
                raise
    raise RuntimeError("429 even after 3 tries")


def linkedin(kw):  # public guest endpoint, no login
    if kw not in _ascii_kw():
        return
    if _li_throttled():
        return
    time.sleep(random.uniform(1, 2.5))
    # r86400 = last 24 hours. Already-seen jobs are skipped, so a blocked run loses nothing:
    # the job is simply picked up on the next run that gets through.
    u = ("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
         + up.urlencode({"keywords": kw, "location": "Egypt", "f_TPR": "r86400",
                         "sortBy": "DD", "start": 0}))
    try:
        soup = linkedin_get(u)
    except Exception as e:
        # One keyword's 429 must not kill the other ~20 keywords: skip it,
        # the next run retries it (already-seen jobs are skipped anyway).
        _LI_429[0] += 1
        print(f"[warn] linkedin '{kw}': {str(e)[:50]}")
        return
    _LI_429[0] = 0
    for li in soup.select("li"):
        a = li.select_one("a.base-card__full-link")
        if a:
            yield dict(title=txt(li.select_one(".base-search-card__title")),
                       company=txt(li.select_one(".base-search-card__subtitle")),
                       url=a["href"].split("?")[0], source="LinkedIn",
                       location=txt(li.select_one(".job-search-card__location")),
                       age_min=parse_age_minutes(txt(li)))


def linkedin_arab(_keywords):
    """Remote-only LinkedIn search in the Gulf for the medical keywords (one OR-query per country)."""
    terms = _arab_kw()
    if not terms:
        return
    query = " OR ".join(f'"{t}"' for t in terms)
    # Rotate 2 of the 4 Gulf countries per run (slot changes every 15 min):
    # each country is covered every other run instead of all 4 every run.
    _slot = (datetime.now().hour * 4 + datetime.now().minute // 15) % 2
    for country in ARAB_COUNTRIES[:4][_slot * 2:(_slot + 1) * 2]:
        if _li_throttled():
            break
        time.sleep(random.uniform(1, 2.5))
        u = ("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
             + up.urlencode({"keywords": query, "location": country, "f_TPR": "r86400",
                             "f_WT": "2", "sortBy": "DD", "start": 0}))  # f_WT=2 -> remote only
        try:
            soup = linkedin_get(u)
        except Exception as e:
            _LI_429[0] += 1
            print(f"[warn] linkedin gulf {country}: {str(e)[:50]}")
            continue
        _LI_429[0] = 0
        n = 0
        for li in soup.select("li"):
            a = li.select_one("a.base-card__full-link")
            if a:
                n += 1
                yield dict(title=txt(li.select_one(".base-search-card__title")),
                           company=txt(li.select_one(".base-search-card__subtitle")),
                           url=a["href"].split("?")[0], source=f"LinkedIn ({country} remote)",
                           location=txt(li.select_one(".job-search-card__location")) or country,
                           age_min=parse_age_minutes(txt(li)),
                           note="⚠️ ريموت في " + country + ". اتأكد إنه مفتوح لشغل من مصر قبل ما تقدم")
        print(f"[info] linkedin gulf remote {country}: {n} results")


linkedin_arab.all_kw = True


def _tanqeeb_card_info(a):
    """Company + location from the Tanqeeb search card around a job link.
    Best-effort: the card top line reads 'On-site - Egypt - Cairo' and a
    row inside the card reads 'Company Name | Egypt - Cairo'. The company
    row is NOT an ancestor of the title link, so we climb to the
    .search-job-card container and search inside it. Returns ("", "")
    when the card does not carry them."""
    node, card = a, None
    for _ in range(7):
        node = node.parent
        if node is None:
            break
        if "search-job-card" in (node.get("class") or []):
            card = node
            break
    if card is None:
        return "", ""
    company, location = "", ""
    top = card.select_one(".search-job-card-top")
    if top:
        for p in [x.strip() for x in top.get_text(" | ", strip=True).split("|")]:
            if "cairo" in p.lower() or "giza" in p.lower():
                location = p.split(" - ")[-1].strip()  # 'On-site - Egypt - Cairo' -> 'Cairo'
                break
    for el in card.find_all("div"):
        t = el.get_text(" | ", strip=True)
        m = re.match(r"^(.+?)\s*\|\s*(Egypt.*|Cairo.*)$", t)
        if m:
            cand = m.group(1).strip()
            if 2 <= len(cand) <= 80 and cand.lower() not in ("full time", "part time"):
                company = cand
                break
    return company, location


def tanqeeb(kw):
    """Tanqeeb answers plain requests fine (200) from most IPs and its job links
    are in the HTML — but GitHub's IPs get 403 even with curl_cffi, so on GitHub
    only the browser version below (tanqeeb_b) runs. This plain one is kept for
    local testing."""
    s = get("https://egypt.tanqeeb.com/jobs/search?keywords=" + up.quote(kw))
    for a in s.select("a[href*='/jobs-in-egypt/all/jobs/']"):
        if len(txt(a)) > 5:
            comp, loc = _tanqeeb_card_info(a)
            yield dict(title=txt(a), company=comp, location=loc,
                       url=up.urljoin("https://egypt.tanqeeb.com", a["href"]).split("?")[0],
                       source="Tanqeeb", age_min=_age_from_card(a))


def _strip_html(h):
    if not h:
        return ""
    return re.sub(r"\s+", " ", BeautifulSoup(h, "html.parser").get_text(" ")).strip()


def _wuzzuf_salary(a):
    """Structured salary from the Wuzzuf feed, e.g. '8000–12000 EGP شهرياً'.
    '' when the ad hides the salary or gives no numbers (never parsed out
    of free text)."""
    sal = a.get("salary") or {}
    if a.get("hideSalary"):
        return ""
    mn, mx = sal.get("min"), sal.get("max")
    mn = mn if isinstance(mn, (int, float)) and mn > 0 else None
    mx = mx if isinstance(mx, (int, float)) and mx > 0 else None
    if not mn and not mx:
        return ""
    cur = ((sal.get("currency") or {}).get("code") or "EGP")
    per = ((sal.get("period") or {}).get("translations") or {}).get("period") or {}
    per_en = (per.get("en") or "").lower()
    per_txt = "شهرياً" if "month" in per_en else ("سنوياً" if "year" in per_en else "")
    amt = f"{mn:,.0f}–{mx:,.0f}" if (mn and mx and mn != mx) else f"{(mn or mx):,.0f}"
    return (amt + " " + cur + (" " + per_txt if per_txt else "")).strip()


def wuzzuf_api(keywords):
    """Wuzzuf via its own JSON API (the one its website uses) — plain HTTPS,
    no browser. GET /api/job?sort=-postedAt&page[size]=100 returns the newest
    jobs with exact postedAt + location; we filter client-side by city. This
    is the fix for Cloudflare blocking the browser scraper on GitHub's IPs:
    the site's HTML pages and the POST /api/search/job endpoint are both
    blocked there (403 / 415), but this GET feed answers 200. One request per
    run — keywords are ignored, the feed covers everything new. (Found via the
    pywuzzuf client, which documents the same endpoints.)
    Company: the feed has no company NAME in attributes — only
    relationships.company.data.id. include=company returns the names in
    the response's `included` array (verified 2026-12-08). The feed also
    carries description + requirements (used for the body-text check, no
    extra fetch) and a structured salary object."""
    def _en(obj):
        """English name from a Wuzzuf object: .name is Arabic by default,
        the English one lives in .translations.name.en."""
        if not isinstance(obj, dict):
            return ""
        tr = obj.get("translations") or {}
        name = tr.get("name") or {}
        if isinstance(name, dict):
            return (name.get("en") or obj.get("name") or "").strip().lower()
        return (obj.get("name") or "").strip().lower()

    # Two pages (200 newest jobs): page 1 alone only covers the last few
    # hours, so after any missed run the older jobs would never reappear.
    all_jobs = []
    companies = {}  # company id -> English name, from `included`
    try:
        for page in (1, 2):
            d = get_json("https://wuzzuf.net/api/job",
                         params={"sort": "-postedAt", "page[size]": 100,
                                 "page[number]": page, "include": "company"})
            for inc in d.get("included") or []:
                if inc.get("type") == "company":
                    nm = ((inc.get("attributes") or {}).get("name") or "").strip()
                    if nm:
                        companies[str(inc.get("id"))] = nm
            items = d.get("data") or []
            all_jobs.extend(items)
            if len(items) < 100:
                break  # last page
    except Exception as e:
        print(f"[warn] wuzzuf_api: {str(e)[:80]}")
        if not all_jobs:
            return
    kept = 0
    for job in all_jobs:
        a = job.get("attributes") or {}
        title = (a.get("title") or "").strip()
        uri = a.get("uri") or ""
        if not title or not uri:
            continue
        loc = a.get("location") or {}
        city = _en(loc.get("city"))
        country = _en(loc.get("country"))
        wa = a.get("workplaceArrangement") or {}
        wa_tr = wa.get("translations") or {}
        wa_disp = wa_tr.get("displayed_name") or {}
        remote = "remote" in (wa_disp.get("en") or wa.get("displayedName") or "").lower()
        if country and country != "egypt":
            continue
        if not remote and city and not any(c in city for c in CAIRO):
            continue  # on-site outside Cairo/Giza
        kept += 1
        rel = (job.get("relationships") or {}).get("company") or {}
        cid = str(((rel.get("data") or {}).get("id")) or "")
        loc_disp = " ".join(w.capitalize() for w in city.split()) if city else ""
        if not loc_disp and remote:
            loc_disp = "Remote"
        body = _strip_html((a.get("description") or "") + " " + (a.get("requirements") or ""))
        yield dict(title=title, company=companies.get(cid, ""),
                   url="https://wuzzuf.net/" + uri,
                   source="Wuzzuf", location=loc_disp, salary=_wuzzuf_salary(a),
                   body=body[:6000] if body else "",
                   age_min=parse_age_minutes(a.get("postedAt") or ""))
    print(f"[info] wuzzuf_api: newest feed, kept {kept} Cairo/Giza/remote jobs")


wuzzuf_api.all_kw = True


# NOTE (fixed 2026-12-03): the old plain-requests bayt() is gone — Bayt answers 403
# to requests/curl. Only the browser version below (bayt_b) gets through.


def _jooble_post(payload):
    """POST one search to the Jooble API and return the parsed JSON.
    Env key first; otherwise the registered custom.jooble connector (the
    key is swapped in on egress, never stored in a file or env var).
    Returns None when there is no usable key (caller skips Jooble)."""
    key = os.environ.get("JOOBLE_API_KEY")
    if key:
        r = requests.post(f"https://jooble.org/api/{key}", json=payload, timeout=25)
        r.raise_for_status()
        return r.json()
    try:
        import urllib.request
        import urllib.error
        sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
        from dynamic_credentials import dynamic_credential_entry, read_json_response

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                raise RuntimeError("redirect refused")

        surr = str(dynamic_credential_entry("custom.jooble")["surrogate"]).strip()
        req = urllib.request.Request(f"https://jooble.org/api/{surr}",
                                     data=json.dumps(payload).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        # NOTE: do NOT call add_surrogate_to_request here — the Jooble key
        # uses url_path_segment placement, which must be applied in the URL
        # before Request creation (the egress proxy swaps the surrogate for
        # the real key). Calling it raises DynamicCredentialError, which the
        # handler below then misreports as "no API key".
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=25) as resp:
            return read_json_response(resp)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            print("[warn] jooble: daily limit hit (429) — skipping until midnight UTC")
            return None
        raise
    except Exception as e:
        print(f"[warn] jooble: {type(e).__name__} — set JOOBLE_API_KEY or register the "
              "custom.jooble connector (one-time secure setup)")
        return None


def jooble(keywords):  # official free API: https://jooble.org/api/about
    """Jooble's free plan is 100 requests/day per key (resets midnight UTC;
    429 = daily limit exceeded). The old code made ~60 calls PER RUN (one per
    keyword x Egypt + remote + 6 Arab countries) and burned the whole daily
    quota in the first two runs — that is why every later run 429'd. Now: at
    most ONE call per run, one rotating keyword, Cairo only. (Changed
    2026-12-06: location "Egypt" returned US jobs mislabeled as Egypt — e.g.
    Walmart/FedEx/Hilton — while his Jooble email alerts use Cairo/40 km and
    return real jobs, so the API query now matches the alerts. Later the same
    day: bare "Cairo" was read by Jooble as Cairo, GA (Georgia, USA) — places
    e.g. ['cairo, ga'], U.S. Navy/TSA jobs — and the CAIRO substring filter
    accepted "cairo, ga" too, so the query is now "Cairo, Egypt" and the
    filter drops Georgia locations.) No time gate:
    with the bot on a 20-minute cadence there are at most ~72 runs/day, so
    one call per run stays under the 100/day limit. (An earlier minute<20
    gate was retired 2026-12-04: the bot's fast phase starts 8-19 min after
    the run starts because the runner setup is slow, so the gate fired only
    when setup happened to be fast — run #47249749768 missed it entirely
    after a 19-min setup. If the cadence ever drops below ~15 min, re-add a
    gate or a daily counter.) Jooble is an aggregator (its jobs come from
    other boards, already delayed), so a ~10-hour cycle per keyword is fine;
    the fast sources cover the rest. The Cairo query returns Cairo jobs;
    Gulf remote is covered by LinkedIn."""
    now = datetime.now()
    kw = keywords[(now.hour * 3 + now.minute // 15) % len(keywords)]
    # ResultOnPage=100: the API's default page is ~30, and the Arabic
    # keywords hit that cap while fresher jobs sit deeper in the pool —
    # one bigger page costs the same single daily-quota call as a small
    # one. radius=40 matches his Jooble email alerts (Cairo, 40 km).
    resp = _jooble_post({"keywords": kw, "location": "Cairo, Egypt",
                         "radius": "40", "ResultOnPage": 100})
    if resp is None:
        return
    jobs = resp.get("jobs", [])
    kept = 0
    places = []
    for j in jobs:
        loc = (j.get("location") or "").lower()
        if "georgia" in loc or ", ga" in loc:
            continue  # "Cairo, GA" = Cairo, Georgia (USA), not Cairo, Egypt
        if loc not in places and len(places) < 6:
            places.append(loc)
        ttl = j.get("title", "").lower()
        snip = j.get("snippet", "").lower()
        in_cairo = any(x in loc for x in CAIRO)
        if not in_cairo and loc.strip() in ("egypt", "مصر", "egypt, egypt"):
            # Jooble gives only the country. Keep it unless the ad names another governorate.
            text = " ".join([ttl, snip])
            in_cairo = not any(x in text for x in OTHER_GOV)
        loc_is_remote = any(x in loc for x in REMOTE)
        # Remote: the LOCATION or the TITLE must say so. A description that only mentions
        # remote work is not enough, and a real on-site place (e.g. "Oregon State") never counts.
        remote_by_title = any(x in ttl for x in REMOTE) and (not loc or loc_is_remote)
        remote_by_text = (not loc or loc_is_remote) and any(x in snip for x in REMOTE_STRONG)
        is_remote = loc_is_remote or remote_by_title or remote_by_text
        restricted = any(x in " ".join([loc, ttl, snip]) for x in RESTRICTED)
        global_ok = any(x in " ".join([loc, ttl, snip]) for x in GLOBAL)
        note = ""
        if in_cairo:
            pass
        elif _arab_place(loc):
            # In the Gulf the place is real, so "remote" must come from the title, the place,
            # or a clear phrase like "work from home" (a bare "remote" in the text is not enough)
            gulf_remote = (is_remote or any(x in ttl for x in REMOTE)
                           or any(x in snip for x in REMOTE_STRONG))
            if restricted or not gulf_remote:
                continue  # on-site in the Gulf, or limited to nationals / local presence
            if not global_ok:
                note = "⚠️ ريموت في دولة عربية. اتأكد إنه مفتوح لشغل من مصر قبل ما تقدم"
        elif restricted or not is_remote:
            continue  # on-site abroad / other governorate / remote limited to one country
        elif not global_ok:
            continue  # "Remote" without any sign that Egypt/worldwide is allowed: Jooble shows these
                      # as "requires local presence", so they are not real remote jobs for you
        kept += 1
        yield dict(note=note, title=re.sub(r"<[^>]+>", "", j.get("title", "")).strip(),
                   company=j.get("company", ""), url=j["link"],
                   snippet=re.sub(r"<[^>]+>", "", j.get("snippet", "")).strip(),
                   location=j.get("location", ""),
                   age_min=parse_age_minutes(j.get("updated") or ""),
                   source="Jooble" + (f" ({j['source']})" if j.get("source") else ""))
    print(f"[info] jooble '{kw}': api gave {len(jobs)}, kept {kept}, "
          f"total {resp.get('totalCount')}, places e.g. {places}")


jooble.all_kw = True


def _diag(name, pg, anchors, hide=()):
    """Print what the browser really sees, so the parser can be fixed from real data."""
    print(f"[info] {name}: title='{(pg.title() or '')[:50]}' anchors={len(anchors)} url={up.unquote(pg.url)[:90]}")
    shown, seen_h = 0, set()
    for t, h in anchors:
        d = up.unquote(h)
        if any(x in d for x in hide) or d in seen_h:
            continue
        seen_h.add(d)
        print(f"[info]   {t[:40]!r} -> {d[:110]}")
        shown += 1
        if shown >= 25:
            break


def _anchors(pg):
    pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")  # trigger lazy loading
    pg.wait_for_timeout(1500)
    return pg.eval_on_selector_all("a", "e=>e.map(x=>[x.innerText.trim(), x.href])")


def shaghalni_all(keywords, browser=None):
    """Shaghalni loads jobs from its own JSON API; we open the page in a browser and read that answer.
    Uses the run's shared browser when given (one Chromium launch per run, not one per source)."""
    # Arabic keywords (max 8) + the newest English ones (max 6)
    kws = [k for k in keywords if not k.isascii()][:8] + [k for k in keywords if k.isascii()][:6]
    got = []

    def on_resp(r):
        if "/api/job/jobs?" in r.url and "json" in r.headers.get("content-type", ""):
            try:
                got.append(r.json())
            except Exception:
                pass

    def _run(pg):
        pg.on("response", on_resp)
        job_base = "وظائف"  # confirmed by testing: job pages are shaghalni.com/وظائف/<slug>
        keys_logged = False
        for i, kw in enumerate(kws):
            got.clear()
            q = up.quote(kw)
            page_url = ("https://www.shaghalni.com/%D9%88%D8%B8%D8%A7%D8%A6%D9%81"
                        f"?searchStr={q}&searchCity=1&category=&city=1&str={q}&page=1&get_filters=0")
            pg.goto(page_url, wait_until="networkidle", timeout=45000)
            pg.wait_for_timeout(2500)
            items = [it for d in list(got) for it in (d.get("data") or []) if isinstance(it, dict)]
            print(f"[info] shaghalni '{kw}': {len(items)} jobs from API")
            if items and not keys_logged:
                keys_logged = True
                print(f"[info] shaghalni item keys: {sorted(items[0].keys())}")
            if job_base is None and items:
                # Find the real job-page address: try the usual patterns, keep the one that
                # opens a page showing this job's title
                slug, t0 = str(items[0].get("slug")), str(items[0].get("title"))
                print(f"[info]   sample: {t0!r} | {items[0].get('address_string')!r} | slug={slug!r}")
                for pref in ("وظيفة", "وظائف", "job", "jobs", ""):
                    u = "https://www.shaghalni.com/" + (up.quote(pref) + "/" if pref else "") + up.quote(slug)
                    try:
                        r = pg.goto(u, wait_until="networkidle", timeout=30000)
                        pg.wait_for_timeout(1500)
                        ok = bool(r and r.status < 400 and t0 in pg.inner_text("body")
                                  and "searchStr" not in pg.url)
                        print(f"[info]   try /{pref}/slug -> status {r.status if r else '?'} ok={ok}")
                        if ok:
                            job_base = pref
                            break
                    except Exception as e:
                        print("[info]   try failed:", str(e)[:60])
                if job_base is None:
                    job_base = False  # not found, use the search-page link
            for it in items:
                addr = str(it.get("address_string") or "")
                if any(x in addr for x in OTHER_GOV):
                    continue  # another governorate
                title = str(it.get("title") or it.get("short_title") or "").strip()
                if not title:
                    continue
                # Direct job link: the API used to give a 'slug' (gone now)
                # and now gives 'job_url' instead — use it when it looks
                # like a real job page, else fall back to the slug/search
                # link as before.
                ju = str(it.get("job_url") or "")
                if ju and ("وظائف" in ju or "/job" in ju.lower()) and "searchStr" not in ju:
                    link = ju if ju.startswith("http") else up.urljoin(
                        "https://www.shaghalni.com", ju)
                    link = link.split("?")[0]
                    note = ""
                elif job_base is not False and job_base is not None and it.get("slug"):
                    link = ("https://www.shaghalni.com/" + (up.quote(job_base) + "/" if job_base else "")
                            + up.quote(str(it["slug"])))
                    note = ""
                else:
                    link = f"{page_url}#job-{it.get('id')}"
                    note = "🔎 اللينك بيفتح نتايج البحث في شغلني (دور على اسم الوظيفة)"
                age = None
                # human_timestamps is the relative "منذ X" text (finest age);
                # created_at is a date, which only gives an upper bound.
                for k in ("human_timestamps", "created_at", "published_at", "posted_at", "date",
                          "created", "posted_date", "createdAt", "updated_at", "time_ago", "ago"):
                    if it.get(k):
                        age = parse_age_minutes(str(it[k]))
                        if age is not None:
                            break
                yield dict(title=title, company=str(it.get("employer_name") or ""),
                           url=link, note=note, source="Shaghalni", age_min=age)

    from playwright.sync_api import sync_playwright
    if browser is not None:
        ctx = browser.new_context(user_agent=HEADERS["User-Agent"], locale="ar-EG")
        try:
            yield from _run(ctx.new_page())
        finally:
            ctx.close()
    else:  # standalone use: launch our own browser
        with sync_playwright() as p:
            b = p.chromium.launch()
            ctx = b.new_context(user_agent=HEADERS["User-Agent"], locale="ar-EG")
            try:
                yield from _run(ctx.new_page())
            finally:
                ctx.close()
                b.close()


shaghalni_all.all_kw = True
shaghalni_all.needs_browser = True


def jobzella_all(keywords, browser=None):
    """Jobzella is a JavaScript app; first we only look at what it shows (see [info] lines).
    Uses the run's shared browser when given."""
    def _run(pg):
        for url in ("https://www.jobzella.com/search/jobs", "https://www.jobzella.com/search/jobs?q=call%20center"):
            pg.goto(url, wait_until="networkidle", timeout=45000)
            pg.wait_for_timeout(2000)
            anchors = _anchors(pg)
            _diag("jobzella", pg, anchors, hide=["facebook", "instagram", "twitter", "youtube", "linkedin",
                                                 "/auth/", "about-us", "contact-us", "/search/companies",
                                                 "/search/people", "blog.", "jobfair.", "job-posting"])
            for t, h in anchors:
                if "/job" in up.unquote(h).lower() and len(t) > 8 and "jobzella.com" in h:
                    parts = [x.strip() for x in t.split("\n") if x.strip()]
                    yield dict(title=parts[0], company=parts[1] if len(parts) > 1 else "",
                               url=h.split("?")[0], source="Jobzella")

    from playwright.sync_api import sync_playwright
    if browser is not None:
        ctx = browser.new_context(user_agent=HEADERS["User-Agent"], locale="en-US")
        try:
            yield from _run(ctx.new_page())
        finally:
            ctx.close()
    else:  # standalone use: launch our own browser
        with sync_playwright() as p:
            b = p.chromium.launch()
            ctx = b.new_context(user_agent=HEADERS["User-Agent"], locale="en-US")
            try:
                yield from _run(ctx.new_page())
            finally:
                ctx.close()
                b.close()


jobzella_all.all_kw = True
jobzella_all.needs_browser = True


BROWSER_KW = ["call center", "live chat", "customer service", "customer support",
              "كول سنتر", "خدمة عملاء"]


# --- shared browser: one Chromium launch per run for every browser source ---
# (Launching a browser per source was a big part of the slowness.)
_BROWSER = {"pw": None, "browser": None}


def get_browser():
    """Launch one headless Chromium for the whole run (lazy: only if a browser source runs)."""
    from playwright.sync_api import sync_playwright
    if _BROWSER["browser"] is None:
        _BROWSER["pw"] = sync_playwright().start()
        # JOBBOT_HEADED=1: headed Chromium (under xvfb on GitHub runners).
        # Headless browsers are fingerprinted by Cloudflare; a headed one
        # looks like a real user and sometimes passes where headless 403s.
        # The arg strips the headless automation flag in both modes.
        headed = os.environ.get("JOBBOT_HEADED") == "1"
        _BROWSER["browser"] = _BROWSER["pw"].chromium.launch(
            headless=not headed,
            args=["--disable-blink-features=AutomationControlled"])
    return _BROWSER["browser"]


def close_browser():
    try:
        if _BROWSER["browser"] is not None:
            _BROWSER["browser"].close()
        if _BROWSER["pw"] is not None:
            _BROWSER["pw"].stop()
    except Exception:
        pass
    _BROWSER["browser"] = None
    _BROWSER["pw"] = None


def _li_rotate(keywords):
    """LinkedIn Egypt keywords for THIS run: ~8 at a time, rotating by time
    slot, so the full set cycles in ~3 runs instead of all ~19 every run
    (LinkedIn 429s when asked for everything at once). No keyword is
    starved: the slot advances every 15 min, so every keyword is asked
    at least once every ~45 min."""
    kws = [k for k in keywords if k.isascii()]
    if len(kws) <= 8:
        return kws
    now = datetime.now()
    n_sub = (len(kws) + 7) // 8
    slot = (now.hour * 4 + now.minute // 15) % n_sub
    return kws[slot * 8:(slot + 1) * 8]


def _iter_source(src, keywords, browser=None):
    """Yield jobs from one source: all keywords at once if it takes them, else one by one."""
    if src is linkedin:
        keywords = _li_rotate(keywords)
    if getattr(src, "all_kw", False):
        if getattr(src, "needs_browser", False):
            yield from src(keywords, browser=browser)
        else:
            yield from src(keywords)
    else:
        for kw in keywords:
            yield from src(kw)


def browser_site(name, make_url, link_re=None, selector=None):
    """Open the public page in a real headless Chrome (for sites that reject plain requests).
    Uses the run's shared browser when given; otherwise launches its own.
    If the site shows a block / challenge page we stop and report it, nothing more.
    selector: a CSS selector for job links (title = link text) — use it when the page
    has a known job-card pattern, instead of scanning every anchor."""
    def run(keywords, browser=None):
        from playwright.sync_api import sync_playwright
        _own_pw = None
        if browser is None:  # standalone use: launch our own browser
            _own_pw = sync_playwright().start()
            browser = _own_pw.chromium.launch()
        ctx = None
        try:
            ctx = browser.new_context(user_agent=HEADERS["User-Agent"], locale="en-US",
                                      viewport={"width": 1366, "height": 900})
            pg = ctx.new_page()
            for kw in keywords:
                if kw not in BROWSER_KW:
                    continue
                url = make_url(kw)
                resp = pg.goto(url, wait_until="domcontentloaded", timeout=45000)
                pg.wait_for_timeout(3000)
                title = (pg.title() or "").lower()
                status = resp.status if resp else "?"
                blocked = (resp and resp.status >= 400) or any(
                    x in title for x in ("just a moment", "access denied", "attention required", "forbidden"))
                if blocked and any(x in title for x in ("just a moment", "access denied",
                                                        "attention required", "forbidden")):
                    # Cloudflare's JS challenge usually clears in a few seconds in a real
                    # browser: give it up to ~15s before calling this keyword blocked.
                    # (The old code gave up after 3s, so Wuzzuf died on the first keyword.)
                    for _ in range(7):
                        pg.wait_for_timeout(2000)
                        title = (pg.title() or "").lower()
                        if not any(x in title for x in ("just a moment", "access denied",
                                                       "attention required", "forbidden")):
                            blocked = False
                            break
                if blocked:
                    print(f"[warn] {name}: blocked (status {status}, title '{title[:40]}')")
                    continue  # try the next keyword: blocks are often intermittent (Bayt proved it)
                host = up.urlparse(url).netloc
                if selector:
                    for t, h, card in pg.eval_on_selector_all(
                            selector, "els => els.map(e => [e.innerText.trim(), e.href, "
                            "(e.parentElement && e.parentElement.parentElement ? "
                            "e.parentElement.parentElement.innerText : '')])"):
                        if len(t) > 5:
                            yield dict(title=t.split("\n")[0].strip(), company="",
                                       url=h.split("?")[0], source=name,
                                       age_min=parse_age_minutes(card))
                else:
                    for t, h, card in pg.eval_on_selector_all(
                            "a", "els => els.map(x => [x.innerText.trim(), x.href, "
                            "(x.parentElement && x.parentElement.parentElement ? "
                            "x.parentElement.parentElement.innerText : '')])"):
                        if len(t) > 8 and up.urlparse(h).netloc == host and (link_re is None or re.search(link_re, h)):
                            parts = [x.strip() for x in t.split("\n") if x.strip()]
                            yield dict(title=parts[0], company=parts[1] if len(parts) > 1 else "",
                                       url=h.split("?")[0], source=name,
                                       age_min=parse_age_minutes(card))
        finally:
            if ctx is not None:
                try:
                    ctx.close()
                except Exception:
                    pass
            if _own_pw is not None:
                try:
                    browser.close()
                except Exception:
                    pass
                _own_pw.stop()
    run.__name__ = name
    run.all_kw = True
    run.needs_browser = True
    return run


def _wuzzuf_url(kw):
    if kw.isascii():
        return "https://wuzzuf.net/a/" + "-".join(w.capitalize() for w in kw.split()) + "-Jobs-in-Egypt"
    return "https://wuzzuf.net/search/jobs/?a=hpb&q=" + up.quote(kw)


# Kept for reference only: Cloudflare's challenge never clears on GitHub's
# IPs, so the browser route is dead there — wuzzuf_api (JSON API) replaced it.
wuzzuf_b = browser_site("Wuzzuf", _wuzzuf_url, r"/jobs/p/")
# Bayt: plain requests get 403, so it runs in the shared browser with its job-card selector.
bayt_b = browser_site("Bayt",
                      lambda kw: "https://www.bayt.com/en/egypt/jobs/" + re.sub(r"\s+", "-", kw.strip().lower()) + "-jobs/",
                      selector="li[data-js-job] h2 a")
# Tanqeeb: plain requests get 403 from GitHub's IPs even with curl_cffi, so it
# runs in the shared browser too (job links are the /jobs-in-egypt/all/jobs/ ones).
tanqeeb_b = browser_site("Tanqeeb",
                         lambda kw: "https://egypt.tanqeeb.com/jobs/search?keywords=" + up.quote(kw),
                         selector="a[href*='/jobs-in-egypt/all/jobs/']")
# Indeed (Egypt): plain requests get Cloudflare 403, so it runs in the shared
# browser. Job title links carry data-jk; location is Cairo, newest first.
indeed_b = browser_site("Indeed",
                        lambda kw: "https://eg.indeed.com/jobs?q=" + up.quote(kw)
                        + "&l=Cairo&sort=date",
                        selector="a[data-jk]")
# Glassdoor (Cairo): plain requests get Cloudflare 403, so it runs in the
# shared browser. Search URL is the site's own SEO form:
# /Job/cairo-<slug>-jobs-SRCH_IL.0,5_IC3438985_KO6,<6+len(slug)>.htm
# (IC3438985 = Cairo; verified against real Glassdoor result URLs).
# Arabic keywords map to their English equivalents — Glassdoor has no
# Arabic search pages. Job links are /job-listing/... pages.
_GD_KW = {"call center": "call-center", "live chat": "live-chat",
          "customer service": "customer-service",
          "customer support": "customer-support",
          "كول سنتر": "call-center", "خدمة عملاء": "customer-service"}


def _glassdoor_url(kw):
    slug = _GD_KW.get(kw.strip().lower(), re.sub(r"\s+", "-", kw.strip().lower()))
    return ("https://www.glassdoor.com/Job/cairo-" + slug + "-jobs-SRCH_IL.0,5_IC3438985"
            f"_KO6,{6 + len(slug)}.htm")


glassdoor_b = browser_site("Glassdoor", _glassdoor_url, link_re=r"/job-listing/")


def _fa(slug):
    return "https://forasna.com/a/" + up.quote(slug)


# Public category pages on Forasna: (url, trusted)
# trusted = the page is already call-center / support only, so skip the title filter
FORASNA_PAGES = [
    (_fa("وظائف-كول-سنتر-في-القاهرة"), True),
    (_fa("وظائف-كول-سنتر-Call-Center-في-مصر"), True),
    (_fa("وظائف-خدمة-عملاء-في-مصر"), True),
    (_fa("وظائف-دعم-فنى-في-مصر"), True),
    (_fa("وظائف-عمل-من-المنزل"), False),  # remote: any place, but the title must match
    # copywriting pages (address guessed from the site's pattern; skipped with a warning if missing)
    (_fa("وظائف-كوبي-رايتر-في-القاهرة"), True),
    (_fa("وظائف-كوبي-رايتر-في-مصر"), True),
]


def _forasna_card_info(a):
    """Company, location and (labelled) salary from a Forasna result card.
    Card text reads: 'Title | جديدة | منذ X | Company | - | Location | ... |
    الراتب الأساسي: | 3000 - 5000 جنيه مصري'. Best-effort; ("", "", "")
    when the card layout does not match. The salary is taken only from its
    labelled field and only when it looks like a numeric range."""
    node, card = a, None
    for _ in range(4):
        node = node.parent
        if node is None:
            break
        if "item-details" in (node.get("class") or []):
            card = node
            break
    if card is None:
        return "", "", ""
    parts = [p.strip() for p in card.get_text(" | ", strip=True).split("|")]
    parts = [p for p in parts if p]
    company = location = salary = ""
    age_i = None
    for i, p in enumerate(parts):
        if re.search(r"منذ|ساعة|ساعات|يوم|أيام|دقيقة|دقائق", p):
            age_i = i
            break
    if age_i is not None:
        rest = parts[age_i + 1:]
        for j, p in enumerate(rest):
            if p and p != "-":
                company = p
                for q in rest[j + 1:]:
                    if q == "-":
                        continue
                    location = q
                    break
                break
    for i, p in enumerate(parts):
        if "الراتب الأساسي" in p and i + 1 < len(parts):
            cand = parts[i + 1]
            if re.match(r"^\d[\d,\s]*-\s*\d[\d,\s]*جنيه", cand):
                salary = re.sub(r"\s+", " ", cand).strip()
            break
    return company, location, salary


def forasna(keywords):
    pages = list(FORASNA_PAGES)
    have = {u for u, _ in pages}
    for kw in [k for k in keywords if not k.isascii()][:10]:
        # Forasna has no search box we can use, but it has a page per job title: /a/وظائف-<كلمة>-في-مصر
        url = _fa("وظائف-" + re.sub(r"\s+", "-", kw.strip()) + "-في-مصر")
        if url not in have:
            have.add(url)
            pages.append((url, True))
    for url, trusted in pages:
        try:
            found = get(url).select("a[href*='/job/p/']")
        except Exception as e:
            msg = str(e)
            if "404" in msg:
                print(f"[info] forasna no page for {up.unquote(url)[-34:]}")
            else:
                print(f"[warn] forasna page {up.unquote(url)[-30:]}: {msg[:60]}")
            continue
        kept = 0
        for a in found:
            title = txt(a)
            if len(title) < 3:
                continue  # image links
            full = up.unquote(a["href"])  # the slug ends with the place, e.g. ...-الجيزة-444128
            if trusted and not any(x in full for x in ("القاهرة", "الجيزة")):
                continue  # on-site jobs only in Cairo / Giza (the remote page is not filtered)
            kept += 1
            comp, loc, sal = _forasna_card_info(a)
            yield dict(title=title, company=comp, location=loc, salary=sal,
                       note="" if trusted else "🏠 من صفحة العمل من المنزل",
                       url=up.urljoin("https://forasna.com", a["href"]).split("?")[0],
                       source="Forasna", trusted=trusted, age_min=_age_from_card(a))
        print(f"[info] forasna {up.unquote(url)[-38:]}: {len(found)} links, kept {kept}")


forasna.all_kw = True


def generic(name, url_tpl, link_re, base):
    """Fallback for simple sites: any link whose href matches link_re."""
    def run(kw):
        s = get(url_tpl.format(q=up.quote(kw)))
        for a in s.find_all("a", href=re.compile(link_re)):
            if len(txt(a)) > 8:
                yield dict(title=txt(a), company="", url=up.urljoin(base, a["href"]), source=name)
    return run


# ⚠️ generic ones are best-effort: verify the URL pattern on each site
# Fast sources (plain HTTP) — main() runs these in parallel.
SOURCES = [
    linkedin, linkedin_arab, jooble, forasna, wuzzuf_api,
]

# Browser sources — main() runs these one after another on ONE shared Chromium
# (get_browser), instead of launching a browser per source.
# Shaghalni first: Bayt's Cloudflare challenge waits used to eat the whole
# time budget before Shaghalni ever ran. tanqeeb_b is gone (2026-12-07):
# it gets 403 on GitHub's IPs and there is no working browser on the VM —
# the VM fetcher queue is the only Tanqeeb path now.
BROWSER_SOURCES = [
    shaghalni_all, bayt_b, jobzella_all,
]

# Queue-only sources for the GitHub browser run (JOBBOT_QUEUE_ONLY=1):
# the browser sources that need a real browser, PLUS Indeed + Glassdoor
# (both Cloudflare-blocked on plain requests). jobzella_all is OUT of scope
# (user decision) and stays out. The GitHub run only COLLECTS into
# browser_queue.json; the VM run drains it and sends (see queue_only_main).
# indeed_b / glassdoor_b are NOT in this list: two live GitHub runs
# (headless AND headed Chromium under xvfb, 2026-12-08) both 403'd on
# every keyword — Indeed with Cloudflare "just a moment", Glassdoor with
# a sign-in wall ("please sign in to continue", and no login is approved
# for the bot). No free workaround is left to try (headed browser was the
# last one; residential proxies are paid). Their definitions stay above so
# they can return if the wall ever lifts. Bayt stays in the list: it 403s
# most runs but historically passed ~0-1/run, so it is worth the ~2 min.
BROWSER_QUEUE_SOURCES = [
    shaghalni_all, bayt_b,
]


# Keywords added from this file. Each batch is applied ONCE (the saved settings win after that),
# so /remove from Telegram keeps working. To add more later, add a new batch with a new name.
PRESET_BATCHES = {
    "medical-1": ["medical claims", "medical approval", "medical scribe",
                  "medical call center", "home care", "medical case management"],
    # Arabic versions (my guesses of how Egyptian ads write them). Remove any with /remove
    "medical-ar": ["مطالبات طبية", "موافقات طبية", "رعاية منزلية", "تمريض منزلي",
                   "ادارة حالات طبية", "كول سنتر طبي"],
}

START = time.time()
DEFAULTS_VERSION = 4
NEW_DEFAULTS = {  # added in version 2; "online chat operator" added in version 3
    # (2026-12-06: his Jooble email-alert keyword — was missing from KEYWORDS entirely)
    "keywords": ["online chat operator",
                 "medical claims specialist", "medical approval specialist", "medical scribe",
                 "medical account call center", "home care specialist", "medical case management"],
    "relevant": ["medical claims", "medical approval", "medical scribe", "medical account",
                 "home care", "medical case", "case management"],
    # version 4: BPO company blocklist (user, 2026-12-08)
    "blocked_companies": ["Raya Contact Center", "Xceed", "Teleperformance",
                          "Concentrix", "Sutherland", "Majorel", "Webhelp",
                          "Etisal International", "Wasla"],
}
TIME_BUDGET = 420      # seconds: stop starting new searches after 7 minutes
MAX_SEND = 30          # max messages per run (Telegram rate limits); the rest go next run
MAX_SEEN = 8000


def tg_send(text):
    """True only if Telegram really accepted the message. Waits when Telegram says 'slow down'.
    Returns False when sending is impossible (e.g. chat id not known yet) —
    callers treat that as 'not delivered', so the job stays unsent and is
    retried on the next run instead of being marked seen and lost."""
    chat = resolve_chat_id()
    if not chat:
        print("[warn] telegram: cannot send, chat id unknown — send /start to the bot once, "
              "the next run will discover it and deliver")
        return False
    for _ in range(4):
        try:
            res = _tg_api("sendMessage", {"chat_id": chat, "text": text[:4000]})
        except Exception as e:
            print("[warn] telegram send:", str(e)[:60])
            time.sleep(3)
            continue
        if res.get("ok"):
            return True
        code = res.get("error_code", 0)
        if code == 429:
            try:
                wait = res.get("parameters", {}).get("retry_after", 5)
            except Exception:
                wait = 5
            time.sleep(min(wait + 1, 60))
            continue
        print("[warn] telegram", code, str(res.get("description", ""))[:80])
        return False
    return False


def format_age(age_min):
    """Human Arabic age, e.g. 'الآن', 'منذ ساعتين', 'منذ 3 أيام'."""
    if age_min is None:
        return ""
    try:
        age_min = int(age_min)
    except (TypeError, ValueError):
        return ""
    if age_min <= 5:
        return "الآن"
    if age_min < 60:
        n = age_min
        return ("منذ دقيقة" if n == 1 else "منذ دقيقتين" if n == 2 else
                f"منذ {n} دقائق" if n <= 10 else f"منذ {n} دقيقة")
    if age_min < 1440:
        h = age_min // 60
        return ("منذ ساعة" if h == 1 else "منذ ساعتين" if h == 2 else
                f"منذ {h} ساعات" if h <= 10 else f"منذ {h} ساعة")
    d = age_min // 1440
    return ("منذ يوم" if d == 1 else "منذ يومين" if d == 2 else
            f"منذ {d} أيام" if d <= 10 else f"منذ {d} يوم")


def notify(j):
    lines = [f"🆕 {j['title']}", f"🏢 {j['company'] or '-'}"]
    if j.get("location"):
        lines.append(f"📍 {j['location']}")
    age = format_age(j.get("age_min"))
    if age:
        lines.append(f"🕐 {age}")
    if j.get("salary"):
        lines.append(f"💰 {j['salary']}")
    lines.append(f"🌐 {j['source']}")
    if j.get("note"):
        lines.append(j["note"])
    lines.append(f"🔗 {j['url']}")
    return tg_send("\n".join(lines))


def send(text):
    tg_send(text)


def is_relevant(low):
    for e in RELEVANT:
        words = e.split()
        if words and all(w in low for w in words):  # "data entry" also matches "Entry Data Clerk"
            return True
    return False


def is_excluded(low):
    for x in EXCLUDE:
        if not x:
            continue
        if x.isascii():  # whole word only, so "c1" does not hit "ABC123"
            if re.search(r"(?<![a-z0-9])" + re.escape(x) + r"(?![a-z0-9])", low):
                return True
        elif x in low:
            return True
    return False


def same_job_key(j):
    if j.get("company"):  # same job posted on two sites
        return "k|" + re.sub(r"\s+", " ", j["title"].lower()).strip() + "|" + j["company"].lower().strip()
    return None


def _norm_company(s):
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def _whole_word(text, word):
    return re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text) is not None


def _blocked_entry_matches(company_norm, entry):
    """One blocked name against a normalized company: a single word must
    match as a WHOLE word ('etisal' never matches 'etisalat'); a multi-word
    name matches as a phrase, or by its first word as a whole word
    ('Raya Contact Center' also blocks a plain 'Raya')."""
    e = _norm_company(entry)
    if not e:
        return False
    words = e.split()
    if len(words) == 1:
        return _whole_word(company_norm, words[0])
    if e in company_norm:
        return True
    return _whole_word(company_norm, words[0])


def is_blocked_company(company, blocked=None):
    """True if the company is on the blocklist. Empty company -> False
    (the blocklist cannot filter company-less jobs; the caller may still
    use the LinkedIn URL slug as a fallback)."""
    cn = _norm_company(company)
    if not cn:
        return False
    return any(_blocked_entry_matches(cn, b)
               for b in (blocked if blocked is not None else DEFAULT_BLOCKED_COMPANIES))


def _company_from_linkedin_url(url):
    """Company slug from a LinkedIn job URL ('...-at-concentrix-4483355423'
    -> 'concentrix'). Fallback when the card has no company."""
    m = re.search(r"-at-([a-z0-9][a-z0-9\-]*?)(?:-\d+)?/?$", (url or "").lower())
    if not m:
        return ""
    return m.group(1).replace("-", " ").strip()


def _norm_title(t):
    """Title for dedup: lowercase, punctuation stripped, whitespace
    collapsed. Seniority/branch words are NOT stripped: 'Senior X' vs 'X'
    are different jobs, and stripping them would wrongly merge distinct
    postings."""
    t = re.sub(r"[^\w\s\u0600-\u06ff]", " ", (t or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def _dedup_key_v2(j):
    """New dedup key: normalized title + company + location (when known), so
    genuinely different jobs at one company (different branch/role) are NOT
    merged. None when there is no company — a title+location key without a
    company could merge two different employers' jobs, so it is never
    persisted (consider() uses a title-only key in-run only instead).
    The legacy same_job_key() is still checked too, so keys already stored
    in seen.json stay valid."""
    if not j.get("company"):
        return None
    title = _norm_title(j.get("title") or "")
    if not title:
        return None
    key = "k2|" + title + "|" + _norm_company(j["company"])
    loc = _norm_company(j.get("location") or "")
    if loc:
        key += "|" + loc
    return key


BODY_CHECK_MAX_FETCHES = 8
BODY_CHECK_MAX_SECONDS = 60


def _excluded_term(low):
    """Which EXCLUDE entry matches this lowercased text ('' if none).
    Same whole-word rule as is_excluded, but reports the term for logging."""
    for x in EXCLUDE:
        if not x:
            continue
        if x.isascii():
            if re.search(r"(?<![a-z0-9])" + re.escape(x) + r"(?![a-z0-9])", low):
                return x
        elif x in low:
            return x
    return ""


def _fetch_body_text(j):
    """Fetch a job's description text, or None when it cannot be fetched
    (fail-open: the caller keeps the job). Wuzzuf already carries the body
    in the feed (j['body']); Jooble is skipped (its snippet is already
    checked); browser sources have no detail fetch. LinkedIn needs the
    description block on the guest page — if it is absent, None (never
    guess from page chrome). Forasna/Tanqeeb take a slice around the
    description section, cut before related jobs / footer."""
    if j.get("body"):
        return j["body"]
    src = j.get("source", "")
    if src.startswith("Jooble"):
        return None
    url = j.get("url") or ""
    if not url:
        return None
    try:
        soup = get(url)
    except Exception as e:
        print(f"[info] body fetch failed {src}: {str(e)[:50]}")
        return None
    text = soup.get_text(" ", strip=True)
    if src.startswith("LinkedIn"):
        el = soup.select_one(".description__text") or soup.select_one(".show-more-less-html__markup")
        if el is None:
            return None
        return el.get_text(" ", strip=True)[:8000]
    if src.startswith("Forasna"):
        start = text.find("المهام الوظيفية")
        body = text[start:] if start >= 0 else text[:2500]
        for marker in ("وظائف مشابهة", "وظائف أخرى", "وظائف ذات صلة", "قد يعجبك", "تصفح الشركات"):
            cut = body.find(marker)
            if cut > 0:
                body = body[:cut]
                break
        return body[:8000]
    if src.startswith("Tanqeeb"):
        starts = [i for i in (text.find("Qualifications:"), text.find("Job Description:")) if i >= 0]
        if not starts:
            return None
        body = text[min(starts):]
        for marker in ("Similar Jobs", "More jobs", "Recommended Jobs", "About TanQeeb"):
            cut = body.find(marker)
            if cut > 0:
                body = body[:cut]
                break
        return body[:8000]
    return None


def body_excluded(j, body=None):
    """True if the job's BODY requires B2/fluent/excellent English/German/
    French (whole-word for B2/C1/C2, same rule as the title check).
    False when there is no body text (fail-open)."""
    text = body if body is not None else (j.get("body") or "")
    if not text:
        return False
    return bool(_excluded_term(text.lower()))


HELP = ("أوامر التحكم (ابعتها للبوت هنا):\n"
        "/add كلمة ← يدور على كلمة جديدة (مثال: /add محاسب)\n"
        "/remove كلمة ← يشيل كلمة\n"
        "/exclude كلمة ← يستبعد أي وظيفة عنوانها فيه الكلمة دي\n"
        "/unexclude كلمة ← يرجع الكلمة المستبعدة\n"
        "/block-company اسم الشركة ← يمنع وظايف الشركة دي من كل المصادر (مثال: /block-company Xceed)\n"
        "/unblock-company اسم الشركة ← يرجع الشركة\n"
        "/applied ← رد بيها على رسالة وظيفة عشان تعلّم إنك قدمت عليها (أو: /applied رابط الوظيفة)\n"
        "/save ← رد بيها على رسالة وظيفة عشان تحفظها (أو: /save رابط الوظيفة)\n"
        "/unapply رابط الوظيفة ← يشيل علامة التقديم\n"
        "/unsave رابط الوظيفة ← يشيل الحفظ\n"
        "/list-applied ← الوظايف اللي قدمت عليها\n"
        "/list-saved ← الوظايف المحفوظة\n"
        "/list ← يعرض الإعدادات الحالية\n"
        "التغيير بيتطبق في الدورة الجاية (خلال دقايق).")


_URL_RE = re.compile(r"https?://\S+")


def _url_from_text(t):
    m = _URL_RE.search(t or "")
    if not m:
        return ""
    return m.group(0).rstrip(").,>]\"'").strip()


def _job_info_from_message(text):
    """title/company/location parsed from a job message the bot sent."""
    info = {"title": "", "company": "", "location": ""}
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("🆕"):
            info["title"] = line[1:].strip()
        elif line.startswith("🏢"):
            c = line[1:].strip()
            info["company"] = "" if c == "-" else c
        elif line.startswith("📍"):
            info["location"] = line[1:].strip()
    return info


def _mark_job(state, bucket, url, info):
    """Record a job as applied/saved. Returns False if already recorded."""
    items = state.setdefault(bucket, [])
    if any(it.get("url") == url for it in items):
        return False
    key = _dedup_key_v2({"title": info.get("title", ""), "company": info.get("company", ""),
                         "location": info.get("location", "")}) or ""
    items.append({"url": url, "title": info.get("title", "") or url,
                  "key": key, "date": datetime.now().strftime("%Y-%m-%d %H:%M")})
    return True


def _unmark_job(state, bucket, url):
    items = state.setdefault(bucket, [])
    before = len(items)
    state[bucket] = [it for it in items if it.get("url") != url]
    return len(state[bucket]) < before


def _list_marked(state, bucket, label):
    items = state.get(bucket) or []
    if not items:
        return f"📭 {label}: مفيش حاجة لسه."
    lines = [f"{label} ({len(items)}):"]
    for it in items[-20:]:
        lines.append("• " + (it.get("title") or it.get("url", "")) + " — " + (it.get("date") or ""))
    if len(items) > 20:
        lines.append(f"… و{len(items) - 20} كمان قبل كده.")
    return "\n".join(lines)


def apply_command(st, text, reply_text=None, state=None):
    cmd, _, arg = text.partition(" ")
    cmd, arg = cmd.lower().split("@")[0], arg.strip()
    low = arg.lower()
    if cmd in ("/start", "/help"):
        return HELP
    if cmd == "/list":
        blocked = st.get("blocked_companies") or []
        return ("🔎 كلمات البحث:\n" + "\n".join("• " + k for k in st["keywords"])
                + "\n\n🚫 المستبعد من العناوين:\n"
                + ("\n".join("• " + k for k in st["exclude"]) or "(مفيش)")
                + "\n\n🏢 الشركات المحظورة:\n"
                + ("\n".join("• " + k for k in blocked) or "(مفيش)"))
    if cmd in ("/list-applied", "/list-saved"):
        if state is None:
            return "الأمر ده محتاج حالة البوت — جرّب تاني في الدورة الجاية."
        return _list_marked(state, "applied" if cmd == "/list-applied" else "saved",
                            "📌 قدمت عليها" if cmd == "/list-applied" else "💾 المحفوظة")
    if cmd in ("/applied", "/save", "/unapply", "/unsave"):
        if state is None:
            return "الأمر ده محتاج حالة البوت — جرّب تاني في الدورة الجاية."
        url = _url_from_text(arg) or _url_from_text(reply_text)
        if not url:
            return ("ابعت الأمر ده رد على رسالة وظيفة، أو حط رابط الوظيفة بعده. "
                    "مثال: " + cmd + " https://wuzzuf.net/jobs/p/xxxx")
        info = _job_info_from_message(reply_text)
        bucket = "applied" if cmd in ("/applied", "/unapply") else "saved"
        if cmd in ("/applied", "/save"):
            ok = _mark_job(state, bucket, url, info)
            if not ok:
                return "دي متسجلة أصلاً."
            what = "علّمت إنك قدمت عليها: " if cmd == "/applied" else "حفظتها: "
            return "✅ " + what + (info.get("title") or url)
        ok = _unmark_job(state, bucket, url)
        return "🗑 شلتها." if ok else "الرابط ده مش متسجل أصلاً."
    if cmd in ("/block-company", "/unblock-company"):
        if not arg:
            return "اكتب اسم الشركة بعد الأمر، مثال: " + cmd + " Xceed"
        items = [x.strip() for x in re.split(r"[,\n\u060c]", arg) if x.strip()]
        blocked = st.setdefault("blocked_companies", [])
        if cmd == "/block-company":
            added = []
            for it in items:
                if it.lower() not in [b.lower() for b in blocked]:
                    blocked.append(it)
                    added.append(it)
            return ("🚫 منعت وظايف: " + "، ".join(added)) if added else "الشركة دي محظورة أصلاً."
        lows = [x.lower() for x in items]
        st["blocked_companies"] = [b for b in blocked if b.lower() not in lows]
        return "↩️ رجّعت: " + "، ".join(items)
    if cmd in ("/add", "/remove", "/exclude", "/unexclude") and not arg:
        return "اكتب الكلمة بعد الأمر، مثال: " + cmd + " محاسب"
    items = [x.strip() for x in re.split(r"[,\n\u060c]", arg) if x.strip()]
    if cmd == "/add":
        added, bad = [], []
        for it in items:
            if len(it) < 3 or len(it) > 40:
                bad.append(it)
                continue
            if it.lower() not in [k.lower() for k in st["keywords"]]:
                st["keywords"].insert(0, it)  # newest first, so it is always searched
            if it.lower() not in st["relevant"]:
                st["relevant"].append(it.lower())
            added.append(it)
        msg = ("✅ ضفت: " + "، ".join(added)
               + "\nهتشوف نتايجها في الدورة الجاية (ممكن وظايف كتير مرة واحدة).") if added else ""
        if bad:
            msg += "\n⚠️ اتجاهلت (لازم من 3 لـ 40 حرف): " + "، ".join(bad)
        return msg.strip()
    if cmd == "/remove":
        lows = [x.lower() for x in items]
        st["keywords"] = [k for k in st["keywords"] if k.lower() not in lows]
        st["relevant"] = [k for k in st["relevant"] if k not in lows]
        return "🗑 شيلت: " + "، ".join(items)
    if cmd == "/exclude":
        ok = [x.lower() for x in items if len(x) >= 2]
        for x in ok:
            if x not in st["exclude"]:
                st["exclude"].append(x)
        return ("🚫 هستبعد أي وظيفة عنوانها فيه: " + "، ".join(ok)) if ok else "الكلمة قصيرة جداً."
    if cmd == "/unexclude":
        lows = [x.lower() for x in items]
        st["exclude"] = [k for k in st["exclude"] if k not in lows]
        return "↩️ رجّعت: " + "، ".join(items)
    return None  # not a command we know: ignore


def handle_commands(state):
    """Read messages you sent to the bot and apply them (only from YOUR chat)."""
    chat = resolve_chat_id()
    if not chat:
        return  # chat unknown yet: cannot tell whose commands these are
    try:
        r = _tg_api("getUpdates", {"offset": state.get("tg_offset", 0)})
    except Exception as e:
        print("[warn] telegram commands:", e)
        return
    for u in r.get("result", []):
        state["tg_offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != str(chat):
            continue  # ignore anyone else
        text = (m.get("text") or "").strip()
        if text.startswith("/"):
            reply = apply_command(state["settings"], text,
                                  reply_text=(m.get("reply_to_message") or {}).get("text", ""),
                                  state=state)
            if reply:
                print("[info] command:", text[:40])
                send(reply)


def queue_only_main():
    """Queue-only mode (JOBBOT_QUEUE_ONLY=1, GitHub Actions browser run):
    run ONLY the browser sources and append passing candidates to
    browser_queue.json. Reuses the same filters as consider() (exclusion,
    BPO blocklist, relevance, seen/dedup incl. applied jobs) so the VM
    drain only has to re-check them. Skips handle_commands, Phase 1 fast
    sources, the body check (the VM does it on drain) and notify/send
    entirely; never writes seen.json and never touches Telegram. Exits 0
    with a summary line even if a source is blocked — a blocked source
    just queues nothing this run."""
    global KEYWORDS, RELEVANT, EXCLUDE
    qfile = Path(os.environ.get("JOBBOT_QUEUE_FILE", "browser_queue.json"))
    seen, applied_urls, applied_keys = set(), set(), set()
    try:
        raw = json.loads(Path("seen.json").read_text())
        st0 = raw if isinstance(raw, dict) else {"seen": raw}
        seen = set(st0.get("seen", []))
        st = st0.get("settings", {}) or {}
        if st.get("keywords"):
            KEYWORDS = st["keywords"]
        if st.get("relevant"):
            RELEVANT = st["relevant"]
        if st.get("exclude") is not None:
            EXCLUDE = st["exclude"]
        blocked = st.get("blocked_companies")
        if blocked is None:
            blocked = list(DEFAULT_BLOCKED_COMPANIES)
        applied_urls = {a.get("url") for a in st0.get("applied", []) if a.get("url")}
        applied_keys = {a.get("key") for a in st0.get("applied", []) if a.get("key")}
    except Exception:
        blocked = list(DEFAULT_BLOCKED_COMPANIES)
    existing = []
    if qfile.exists():
        try:
            existing = json.loads(qfile.read_text())
            if not isinstance(existing, list):
                existing = []
        except Exception:
            existing = []
    have_urls = {j.get("url") for j in existing if isinstance(j, dict)}
    batch, new_jobs, per_source = set(), [], {}
    try:
        browser = get_browser()
    except Exception as e:
        print(f"[warn] browser unavailable, queue-only run collects nothing: {e}")
        browser = None
    try:
        if browser is not None:
            for src in BROWSER_QUEUE_SOURCES:
                name = getattr(src, "__name__", "src")
                n_raw = n_kept = 0
                drops = {}
                samples = []

                def _drop(reason):
                    drops[reason] = drops.get(reason, 0) + 1

                try:
                    for j in _iter_source(src, KEYWORDS, browser=browser):
                        n_raw += 1
                        if len(samples) < 3:
                            samples.append(f"{j.get('title', '')} | "
                                         f"{j.get('company', '')} | {j.get('url', '')}")
                        if not j.get("url") or not j.get("title"):
                            _drop("no-url-title")
                            continue
                        if j["url"] in have_urls or j["url"] in batch:
                            _drop("dup-in-queue")
                            continue
                        if is_blocked_company(j.get("company") or "", blocked):
                            _drop("blocked-company")
                            continue
                        k1, k2 = same_job_key(j), _dedup_key_v2(j)
                        if (j["url"] in seen or j["url"] in applied_urls
                                or (k1 and (k1 in seen or k1 in applied_keys))
                                or (k2 and (k2 in seen or k2 in applied_keys))):
                            _drop("seen-or-applied")
                            continue
                        low = j["title"].lower()
                        if is_excluded(low) or (j.get("snippet")
                                                and is_excluded(j["snippet"].lower())):
                            _drop("excluded")
                            continue
                        if not j.get("trusted") and not is_relevant(low):
                            _drop("irrelevant")
                            continue
                        batch.add(j["url"])
                        if k1:
                            batch.add(k1)
                        if k2:
                            batch.add(k2)
                        new_jobs.append({k: j[k] for k in
                                         ("title", "company", "url", "source", "location",
                                          "age_min", "note", "salary") if j.get(k) is not None})
                        n_kept += 1
                except Exception as e:
                    print(f"[warn] {name}: {e}")
                per_source[name] = (n_raw, n_kept)
                print(f"[info] queue-only {name}: {n_raw} raw, {n_kept} new queued, "
                      f"drops: {drops}")
                for s in samples:
                    print(f"[info] queue-only {name} sample: {s[:200]}")
    finally:
        close_browser()
    merged = existing + new_jobs
    qfile.write_text(json.dumps(merged, ensure_ascii=False))
    print(f"queue-only done: {len(new_jobs)} new, {len(merged)} total in {qfile}, "
          f"by source: {per_source}")


def main():
    global KEYWORDS, RELEVANT, EXCLUDE
    try:
        import curl_cffi  # noqa: F401  (Chrome impersonation: without it Forasna returns 403)
    except ImportError:
        print("[warn] curl_cffi is NOT installed: Forasna may return 403. "
              "Add curl_cffi to requirements (pip install curl_cffi).")
    first_run = not SEEN_FILE.exists()
    state = {}
    if not first_run:
        try:
            raw = json.loads(SEEN_FILE.read_text())
        except Exception:
            raw = []
        state = raw if isinstance(raw, dict) else {"seen": raw}  # old file = plain list
    seen_list = list(state.get("seen", []))  # keeps order, oldest first
    seen = set(seen_list)
    st = state.setdefault("settings", {})
    st.setdefault("keywords", list(KEYWORDS))
    st.setdefault("relevant", list(RELEVANT))
    st.setdefault("exclude", list(EXCLUDE))
    st.setdefault("blocked_companies", [])
    state.setdefault("applied", [])
    state.setdefault("saved", [])
    if st.get("defaults_version", 1) < DEFAULTS_VERSION:  # merge new built-in keywords once
        for k in reversed(NEW_DEFAULTS["keywords"]):
            if k.lower() not in [x.lower() for x in st["keywords"]]:
                st["keywords"].insert(0, k)
        for k in NEW_DEFAULTS["relevant"]:
            if k not in st["relevant"]:
                st["relevant"].append(k)
        for k in NEW_DEFAULTS.get("blocked_companies", []):
            if k.lower() not in [x.lower() for x in st.get("blocked_companies", [])]:
                st.setdefault("blocked_companies", []).append(k)
        st["defaults_version"] = DEFAULTS_VERSION
    done_batches = state.setdefault("batches", [])
    for name, kws in PRESET_BATCHES.items():
        if name in done_batches:
            continue
        for kw in reversed(kws):  # newest first, keeps the order written above
            if kw.lower() not in [k.lower() for k in st["keywords"]]:
                st["keywords"].insert(0, kw)
            if kw.lower() not in st["relevant"]:
                st["relevant"].append(kw.lower())
        done_batches.append(name)
    handle_commands(state)
    KEYWORDS, RELEVANT, EXCLUDE = st["keywords"], st["relevant"], st["exclude"]

    cands, batch = [], set()
    late = {"n": 0}
    applied_urls = {a.get("url") for a in state.get("applied", []) if a.get("url")}
    applied_keys = {a.get("key") for a in state.get("applied", []) if a.get("key")}
    blocked = st.get("blocked_companies")
    if blocked is None:
        blocked = list(DEFAULT_BLOCKED_COMPANIES)

    def consider(j):
        """Keep a job only if it is new, not excluded, not from a blocked
        company, not already applied to, and relevant to your keywords.
        Age is NOT a filter (user correction 2026-12-04): every new matching job
        goes out, however old; age is only counted so lateness stays visible."""
        low = j["title"].lower()
        # LinkedIn slug fallback: the card usually has the company, but if
        # it does not, the URL slug after "-at-" names it.
        if not j.get("company") and str(j.get("source", "")).startswith("LinkedIn"):
            j["company"] = _company_from_linkedin_url(j.get("url") or "")
        if is_blocked_company(j.get("company") or "", blocked):
            print(f"[info] company-block: {j['title']} | {j.get('company', '')} | {j['source']}")
            return
        key_legacy = same_job_key(j)
        key_v2 = _dedup_key_v2(j)
        batch_only = None
        if not key_legacy:
            # No company: title-only key, in THIS run's batch only — never
            # persisted, so a same-title job from another employer next run
            # is not hidden forever.
            batch_only = "t|" + _norm_title(j.get("title") or "")
            loc = _norm_company(j.get("location") or "")
            if loc:
                batch_only += "|" + loc
        dbg = str(j.get("source", "")).startswith("Jooble")
        if (j["url"] in applied_urls
                or (key_legacy and key_legacy in applied_keys)
                or (key_v2 and key_v2 in applied_keys)):
            print(f"[info] applied-drop: {j['title']} | {j.get('company', '')}")
            return
        if (j["url"] in seen or j["url"] in batch
                or (key_legacy and (key_legacy in seen or key_legacy in batch))
                or (key_v2 and (key_v2 in seen or key_v2 in batch))
                or (batch_only and batch_only in batch)):
            if dbg:
                print(f"[dbg] jooble drop seen: {j['title']} | {j.get('company','')} | {j['url']}")
            return
        if is_excluded(low) or (j.get("snippet") and is_excluded(j["snippet"].lower())):
            if dbg:
                print(f"[dbg] jooble drop excluded: {j['title']} | {j.get('company','')}")
            return
        if not j.get("trusted") and not is_relevant(low):
            if dbg:
                print(f"[dbg] jooble drop irrelevant: {j['title']} | {j.get('company','')}")
            return  # title unrelated to your keywords
        if (j.get("age_min") or 0) > 30:
            late["n"] += 1
        batch.add(j["url"])
        if key_legacy:
            batch.add(key_legacy)
        if key_v2:
            batch.add(key_v2)
        if batch_only:
            batch.add(batch_only)
        cands.append(j)

    # Phase 1 — fast HTTP sources in PARALLEL (each is I/O-bound). Before this,
    # they ran one after another, so one slow/blocked site (e.g. LinkedIn 429
    # retries) held up everything behind it and TIME_BUDGET skipped the rest.
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # Tanqeeb queue: Tanqeeb is blocked from GitHub's IPs (403 plain and
    # browser, no public API), so a small script on the assistant's VM fetches
    # it there and pushes new jobs into tanqeeb_queue.json in the repo; this
    # run sends them (via consider, so dedup + relevance still apply) and
    # clears the queue. The workflow commits tanqeeb_queue.json back with seen.json.
    qfile = Path("tanqeeb_queue.json")
    queued_jobs = []  # cleared only for entries really delivered (see below)
    if qfile.exists():
        try:
            queued = json.loads(qfile.read_text())
        except Exception:
            queued = []
        if isinstance(queued, list) and queued:
            print(f"[info] tanqeeb queue: {len(queued)} jobs from the VM fetcher")
            for j in queued:
                if isinstance(j, dict) and j.get("url") and j.get("title"):
                    queued_jobs.append(j)
                    consider(j)

    # Browser queue: same semantics as the Tanqeeb queue above. The GitHub
    # browser run (browser-sources.yml, queue-only mode) collects browser
    # sources into browser_queue.json; this run sends them (via consider,
    # so dedup + relevance still apply) and keeps only the undelivered
    # ones. Missing/stale file = no browser jobs this run, never a failure
    # (a GitHub outage pauses ONLY the browser sources).
    bqfile = Path("browser_queue.json")
    browser_queued_jobs = []
    if bqfile.exists():
        try:
            bqueued = json.loads(bqfile.read_text())
        except Exception:
            bqueued = []
        if isinstance(bqueued, list) and bqueued:
            print(f"[info] browser queue: {len(bqueued)} jobs from the GitHub browser run")
            for j in bqueued:
                if isinstance(j, dict) and j.get("url") and j.get("title"):
                    browser_queued_jobs.append(j)
                    consider(j)

    def collect(src):
        out = []
        try:
            for j in _iter_source(src, KEYWORDS):
                out.append(j)
        except Exception as e:
            print(f"[warn] {getattr(src, '__name__', 'src')}: {e}")
        return getattr(src, "__name__", "src"), out

    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {ex.submit(collect, src): src for src in SOURCES}
        for f in as_completed(futs):
            _name, jobs = f.result()
            for j in jobs:
                consider(j)
            if time.time() - START > TIME_BUDGET:
                print("[warn] time budget reached, skipping remaining fast sources")
                break

    # Phase 2 — browser sources, one after another on ONE shared Chromium.
    # Playwright is not thread-safe, so these stay sequential — but sharing the
    # browser removes a Chromium launch per source.
    if os.environ.get("JOBBOT_NO_BROWSER"):
        print("[info] browser sources skipped: no working browser on this VM "
              "(Chromium cannot reach the internet through the egress proxy)")
    browser = None
    try:
        for src in ([] if os.environ.get("JOBBOT_NO_BROWSER") else BROWSER_SOURCES):
            if time.time() - START > TIME_BUDGET:
                print("[warn] time budget reached, skipping", getattr(src, "__name__", "src"))
                continue
            if browser is None:
                try:
                    browser = get_browser()
                except Exception as e:
                    # Browser broken/missing must not kill the run: the fast
                    # sources already collected jobs, and those still go out.
                    print(f"[warn] browser unavailable, skipping browser sources: {e}")
                    break
            try:
                for j in _iter_source(src, KEYWORDS, browser=browser):
                    consider(j)
            except Exception as e:
                print(f"[warn] {getattr(src, '__name__', 'src')}: {e}")
    finally:
        close_browser()

    # Phase 3 — body-text check: drop jobs whose DESCRIPTION (not just the
    # title) requires B2/fluent/excellent English/German/French. Only jobs
    # that already passed the title filters get here; at most 8 detail
    # fetches per run, ~60 s total, fail-open (fetch error = keep the job).
    # Jooble is skipped (its snippet is already checked) and Wuzzuf needs
    # no fetch (its feed already carries the body). The baseline first run
    # skips this: nothing is sent, so there is nothing to drop.
    if cands and not first_run:
        fetches = 0
        deadline = min(START + TIME_BUDGET - 30, time.time() + BODY_CHECK_MAX_SECONDS)
        kept_cands = []
        for j in cands:
            body = j.get("body") or ""
            if not body and fetches < BODY_CHECK_MAX_FETCHES and time.time() < deadline:
                if str(j.get("source", "")).startswith(("LinkedIn", "Forasna", "Tanqeeb")):
                    body = _fetch_body_text(j) or ""
                    fetches += 1
            if body and body_excluded(j, body):
                print(f"[info] body-drop ({_excluded_term(body.lower())}): "
                      f"{j['title']} | {j['source']}")
                batch.discard(j["url"])  # also drops it from the Tanqeeb queue drain
                continue
            kept_cands.append(j)
        cands = kept_cands

    done = []
    if first_run:  # first run only builds the baseline, no spam
        done = cands
    else:
        for j in cands[:MAX_SEND]:
            if notify(j):
                done.append(j)
                time.sleep(1.1)
            else:
                break  # Telegram problem: keep the rest for the next run (nothing is lost)
    for j in done:  # only jobs that were really delivered count as "seen"
        seen_list.append(j["url"])
        k = same_job_key(j)
        if k:
            seen_list.append(k)
        k2 = _dedup_key_v2(j)
        if k2 and k2 != k:
            seen_list.append(k2)
    if queued_jobs:  # only clear queue entries that were really delivered
        # (or were already known): a Telegram failure must not lose them.
        # A queue job stays only if it was accepted as a candidate (in batch)
        # but not delivered; rejected ones (irrelevant / excluded / seen)
        # are dropped so the queue cannot fill with junk.
        sent_urls = {j["url"] for j in done}
        remaining = [j for j in queued_jobs
                     if j.get("url") in batch and j.get("url") not in sent_urls]
        qfile.write_text(json.dumps(remaining, ensure_ascii=False))
        if remaining:
            print(f"[info] tanqeeb queue: {len(remaining)} jobs kept for next run (not delivered)")
    if browser_queued_jobs:  # same rule as the Tanqeeb queue above
        sent_urls = {j["url"] for j in done}
        remaining_b = [j for j in browser_queued_jobs
                       if j.get("url") in batch and j.get("url") not in sent_urls]
        bqfile.write_text(json.dumps(remaining_b, ensure_ascii=False))
        if remaining_b:
            print(f"[info] browser queue: {len(remaining_b)} jobs kept for next run (not delivered)")
    from collections import Counter
    per = Counter(j["source"].split(" ")[0] for j in done)
    left = len(cands) - len(done)
    print(f"{len(done)} {'baseline' if first_run else 'sent'}, {left} waiting for next run, "
          f"{late['n']} of the sent jobs were already older than 30 min when found, by source: {dict(per)}")
    state["seen"] = seen_list[-MAX_SEEN:]
    SEEN_FILE.write_text(json.dumps(state, ensure_ascii=False))


if __name__ == "__main__":
    if os.environ.get("JOBBOT_QUEUE_ONLY"):
        queue_only_main()
    else:
        main()
