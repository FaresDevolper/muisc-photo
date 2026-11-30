"""
song_card.py  —  Cog جاهز للدمج في أي بوت discord.py (يحتاج 2.6 أو أحدث)

الفكرة:
  1) بوت الأغاني (Meow) يرد: "Playing song : <اسم الأغنية> by : <اسم العضو>."
  2) هذا الكوج يقرأ الرد ويستخرج اسم الأغنية.
  3) يجيب صورة الأغنية ومدتها (بحث فقط، بدون تشغيل).
  4) يرسل بطاقة فيها الصورة + الاسم + موجة صوت يتحرك مؤشرها مع وقت الأغنية.
  لا أزرار ولا أوامر ولا تشغيل صوت.
"""
import re
import io
import time
import random
import asyncio

import discord
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont
import yt_dlp

# ===================== إعدادات =====================
SONG_BOT_IDS = []          # فاضية = يشتغل مع أي بوت أغاني (الأفضل). أو حدد آيديات: [123, 456]
ALLOWED_CHANNEL_IDS = []   # فاضية = كل الرومات. أو حط آيديات الرومات: [123, 456]
UPDATE_EVERY = 5           # كل كم ثانية تتحدث الموجة (لا تنزل عن 4 عشان ريت ليمت ديسكورد)
DELETE_AFTER_END = True    # تنحذف البطاقة لما تنتهي الأغنية
DEBUG = True               # يطبع في الكونسول سبب عدم ظهور البطاقة
ACCENT = discord.Colour.from_rgb(124, 92, 255)
# ====================================================


def log(*a):
    if DEBUG:
        print("[song_card]", *a)


# ---------- قراءة رد بوت الأغاني (يدعم أكثر من بوت) ----------
KEYWORDS = re.compile(r"playing|تشغيل|شغلت|يشغل", re.I)

# صيغة Meow: Playing song : <title> by : <user>.
MEOW = re.compile(
    r"Playing\s+song\s*[*_~]*\s*:\s*[*_~]*\s*"
    r"(?P<title>.+)"
    r"[\s*_~]*(?<![A-Za-z0-9])by\s*[*_~]*\s*:\s*[*_~]*\s*"
    r"(?P<user>[^\n]+)",
    re.I | re.S,
)

# صيغ بوتات ثانية. تقدر تضيف صيغة جديدة هنا (لازم تحتوي (?P<title>...))
GENERIC = [
    re.compile(r"(?:now\s+playing|started\s+playing|playing\s+now|playing)\s*[*_~]*\s*[:\-–—]\s*[*_~]*\s*(?P<title>[^\n]+)", re.I),
    re.compile(r"(?:تم\s+)?(?:تشغيل|جاري\s+تشغيل|يتم\s+تشغيل|شغلت)\s*[*_~]*\s*[:\-–—]?\s*[*_~]*\s*(?P<title>[^\n]+)"),
]

BY_SPLIT = re.compile(
    r"\s*[*_~]*\s*(?:requested\s+by|(?<![A-Za-z0-9])by\s*[*_~]*\s*:|بواسطة|طلب(?:ها)?)\s*[*_~]*\s*[:：]?\s*", re.I
)


def clean_song(raw):
    """ينظف النص: يشيل الروابط والمنشن والماركداون، ويفصل اسم الأغنية عن اسم الطالب."""
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", raw)      # [name](url) -> name
    t = re.sub(r"<a?:\w+:\d+>|<[@#][!&]?\d+>", "", t)      # إيموجي ومنشن
    t = re.sub(r"\[\s*\]|\(\s*\)", "", t)
    t = re.sub(r"\s*\n\s*", " ", t).strip()
    user = ""
    parts = list(BY_SPLIT.finditer(t))
    if parts:
        last = parts[-1]
        user = t[last.end():].strip(" *_~.`\u200f\u200e")
        t = t[:last.start()]
    title = t.strip(" *_~.`|\u200f\u200e")
    return (title, user) if title else None


def collect_text(message):
    """يجمع نص الرسالة + نص الإمبدات (لو البوت يرسل إمبد)."""
    parts = [message.content or ""]
    for e in message.embeds:
        for t in (e.title, e.description, e.author.name if e.author else None,
                  e.footer.text if e.footer else None):
            if t:
                parts.append(t)
        for f in e.fields:
            parts.append(f"{f.name} {f.value}")
    return "\n".join(parts)


def parse_song(text):
    m = MEOW.search(text)
    if m:
        title = re.sub(r"\s*\n\s*", " ", m.group("title")).strip(" *_~")
        user = m.group("user").strip(" *_~.\u200f\u200e")
        if title:
            return title, user
    for pat in GENERIC:
        m = pat.search(text)
        if m:
            r = clean_song(m.group("title"))
            if r:
                return r
    return None


def extract_song(message):
    # إمبد بعنوان "Now Playing" واسم الأغنية في الوصف (أغلب بوتات الأغاني)
    for e in message.embeds:
        if e.title and KEYWORDS.search(e.title) and e.description:
            r = clean_song(e.description.split("\n")[0])
            if r:
                return r
    return parse_song(collect_text(message))


# ---------- جلب صورة الأغنية والمدة (بحث فقط) ----------
def _search(query):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": True,
    }
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(f"ytsearch1:{query}", download=False)
    entries = (info or {}).get("entries") or []
    if not entries:
        return None
    e = entries[0]
    thumb = None
    ths = e.get("thumbnails") or []
    if ths:
        thumb = ths[-1].get("url")
    if not thumb and e.get("id"):
        thumb = f"https://i.ytimg.com/vi/{e['id']}/hqdefault.jpg"
    return {
        "duration": e.get("duration") or 0,
        "thumb": thumb,
        "uploader": e.get("uploader") or e.get("channel") or "",
    }


# ---------- رسم الموجة ----------
def fmt(sec):
    m, s = divmod(int(sec), 60)
    return f"{m}:{s:02d}"


def make_wave(seed, pos, dur, w=900, h=150):
    rnd = random.Random(seed)  # نفس الأغنية = نفس شكل الموجة دايمًا
    n = 96
    raw = [rnd.random() for _ in range(n + 4)]
    vals = [(sum(raw[i:i + 5]) / 5) * (0.7 + 0.6 * rnd.random()) for i in range(n)]
    lo, hi = min(vals), max(vals)
    vals = [0.16 + 0.84 * (v - lo) / (hi - lo + 1e-9) for v in vals]

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    prog = min(max(pos / dur, 0), 1) if dur else 0
    bw = w / n
    mid = (h - 32) / 2
    for i, v in enumerate(vals):
        bh = v * (h - 50)
        x = i * bw
        played = (i + 0.5) / n <= prog
        col = (150, 120, 255, 255) if played else (125, 125, 145, 200)
        d.rounded_rectangle([x + 1.5, mid - bh / 2, x + bw - 1.5, mid + bh / 2], radius=3, fill=col)
    kx = min(max(prog * w, 10), w - 10)
    d.ellipse([kx - 10, mid - 10, kx + 10, mid + 10], fill=(255, 255, 255, 255))

    font = ImageFont.load_default(size=22)
    left = fmt(pos) if dur else "--:--"
    right = fmt(dur) if dur else "--:--"
    d.text((2, h - 28), left, fill=(225, 225, 235, 255), font=font)
    d.text((w - d.textlength(right, font=font) - 2, h - 28), right, fill=(225, 225, 235, 255), font=font)

    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


async def wave_file(track, pos):
    buf = await asyncio.to_thread(make_wave, track["title"], pos, track["duration"])
    return discord.File(buf, "wave.png")


# ---------- بناء البطاقة ----------
def build_view(track):
    parts = [p.strip() for p in track["title"].split("|") if p.strip()]
    heading = (parts[0] if parts else track["title"])[:80]
    sub = parts[1] if len(parts) > 1 else track["uploader"]
    lines = ["-# 🟣 **NOW PLAYING**", f"## {heading}"]
    if sub:
        lines.append(sub[:80])
    if track["user"]:
        lines.append(f"-# Requested by {track['user']}")
    text = discord.ui.TextDisplay("\n".join(lines))
    head = (
        discord.ui.Section(text, accessory=discord.ui.Thumbnail(track["thumb"]))
        if track["thumb"]
        else text
    )
    gallery = discord.ui.MediaGallery(discord.MediaGalleryItem("attachment://wave.png"))
    v = discord.ui.LayoutView(timeout=None)
    v.add_item(discord.ui.Container(head, gallery, accent_colour=ACCENT))
    return v


# ---------- الكوج ----------
class SongCard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.cards = {}  # guild_id -> (message, task)
        self.gen = {}    # guild_id -> رقم آخر أغنية (يمنع تداخل الأغاني السريعة)

    def cog_unload(self):
        for _, task in self.cards.values():
            task.cancel()

    @commands.Cog.listener()
    async def on_message(self, message):
        if not message.guild or not message.author.bot:
            return
        if message.author.id == self.bot.user.id:
            return
        if SONG_BOT_IDS and message.author.id not in SONG_BOT_IDS:
            return
        if ALLOWED_CHANNEL_IDS and message.channel.id not in ALLOWED_CHANNEL_IDS:
            return
        parsed = extract_song(message)
        if not parsed:
            text = collect_text(message)
            if not text.strip() and not message.embeds:
                log("وصلت رسالة بوت فاضية: تأكد إن Message Content Intent مفعّل")
            elif KEYWORDS.search(text):
                log("رسالة فيها playing بس الصيغة غير معروفة:", repr(text[:200]))
            return
        title, user = parsed
        asyncio.create_task(self.make_card(message, title, user))

    async def make_card(self, message, title, user):
        key = message.guild.id
        self.gen[key] = self.gen.get(key, 0) + 1
        my_gen = self.gen[key]
        start_ts = message.created_at.timestamp()

        meta = None
        try:
            meta = await asyncio.to_thread(_search, title)
        except Exception as e:
            log("فشل البحث عن الصورة/المدة:", e)
        meta = meta or {"duration": 0, "thumb": None, "uploader": ""}
        track = {"title": title, "user": user, **meta}

        if self.gen.get(key) != my_gen:
            return  # جات أغنية أحدث أثناء البحث
        await self.clear(key)
        try:
            pos = max(0, time.time() - start_ts)
            msg = await message.channel.send(view=build_view(track), file=await wave_file(track, pos))
        except discord.HTTPException as e:
            log("فشل إرسال البطاقة (تأكد من صلاحيات Send Messages و Attach Files):", e)
            return
        task = asyncio.create_task(self.run(key, msg, track, start_ts))
        self.cards[key] = (msg, task)

    async def run(self, key, msg, track, start_ts):
        dur = track["duration"]
        try:
            while dur:
                await asyncio.sleep(UPDATE_EVERY)
                pos = time.time() - start_ts
                if pos >= dur:
                    break
                try:
                    await msg.edit(view=build_view(track), attachments=[await wave_file(track, pos)])
                except discord.NotFound:
                    return
                except discord.HTTPException as e:
                    log("تعذر تحديث البطاقة:", e)
            if dur:
                if DELETE_AFTER_END:
                    try:
                        await msg.delete()
                    except discord.HTTPException:
                        pass
                else:
                    try:
                        await msg.edit(view=build_view(track), attachments=[await wave_file(track, dur)])
                    except discord.HTTPException:
                        pass
        finally:
            cur = self.cards.get(key)
            if cur and cur[0].id == msg.id:
                self.cards.pop(key, None)

    async def clear(self, key):
        old = self.cards.pop(key, None)
        if old:
            msg, task = old
            task.cancel()
            try:
                await msg.delete()
            except discord.HTTPException:
                pass


async def setup(bot):
    await bot.add_cog(SongCard(bot))
