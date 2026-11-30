import os
import io
import time
import random
import asyncio
import threading

import discord
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFont
import yt_dlp
from flask import Flask

TOKEN = os.getenv("DISCORD_TOKEN")
ACCENT = discord.Colour.from_rgb(124, 92, 255)

YDL_OPTS = {
    "format": "bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "default_search": "ytsearch",
    "source_address": "0.0.0.0",
}
COOKIES = os.getenv("YT_COOKIES_FILE")  # اختياري: ملف cookies.txt لو يوتيوب حظر السيرفر
if COOKIES:
    YDL_OPTS["cookiefile"] = COOKIES

FILTERS = {
    "none": ("بدون فلتر", ""),
    "bass": ("Bass Boost", "bass=g=12"),
    "nightcore": ("Nightcore", "asetrate=48000*1.2,aresample=48000"),
    "slow": ("Slowed", "atempo=0.85"),
    "8d": ("8D", "apulsator=hz=0.08"),
}


# ---------- Helpers ----------
def fmt(sec):
    m, s = divmod(int(sec), 60)
    return f"{m}:{s:02d}"


def _extract(query):
    with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
        info = ydl.extract_info(query, download=False)
        if "entries" in info:
            info = info["entries"][0]
        return info


async def extract(query):
    return await asyncio.get_running_loop().run_in_executor(None, _extract, query)


def track_from(info):
    return {
        "title": info.get("title", "Unknown"),
        "webpage_url": info.get("webpage_url") or info.get("url"),
        "thumb": info.get("thumbnail"),
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": info.get("duration") or 0,
        "stream": info.get("url"),
    }


def make_wave(title, pos, dur, w=900, h=140):
    """يرسم موجة الصوت: الأعمدة نفس الأغنية دايمًا (seed من الاسم) والمؤشر يتحرك مع الوقت."""
    rnd = random.Random(title)
    n = 90
    heights = [min(1.0, max(0.12, abs(rnd.gauss(0.5, 0.28)))) for _ in range(n)]
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    prog = min(max(pos / dur, 0), 1) if dur else 0
    bw = w / n
    mid = (h - 30) / 2
    for i, v in enumerate(heights):
        bh = v * (h - 44)
        x = i * bw
        played = (i + 0.5) / n <= prog
        col = (150, 120, 255, 255) if played else (125, 125, 145, 210)
        d.rounded_rectangle([x + 2, mid - bh / 2, x + bw - 2, mid + bh / 2], radius=3, fill=col)
    kx = min(max(prog * w, 10), w - 10)
    d.ellipse([kx - 10, mid - 10, kx + 10, mid + 10], fill=(255, 255, 255, 255))
    font = ImageFont.load_default(size=22)
    d.text((2, h - 28), fmt(pos), fill=(225, 225, 235, 255), font=font)
    t = fmt(dur)
    d.text((w - d.textlength(t, font=font) - 2, h - 28), t, fill=(225, 225, 235, 255), font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


def btn(emoji, cb, style=discord.ButtonStyle.secondary):
    b = discord.ui.Button(emoji=emoji, style=style)
    b.callback = cb
    return b


# ---------- Player ----------
class Player:
    def __init__(self, bot, guild):
        self.bot = bot
        self.guild = guild
        self.queue = []
        self.current = None
        self.msg = None
        self.channel = None
        self.loop = False
        self.volume = 0.5
        self.filter = "none"
        self.started = 0.0
        self.offset = 0.0
        self.paused_at = None
        self.switching = False

    @property
    def vc(self):
        return self.guild.voice_client

    @property
    def position(self):
        if not self.current:
            return 0
        if self.paused_at:
            pos = self.offset + self.paused_at - self.started
        else:
            pos = self.offset + time.monotonic() - self.started
        return min(pos, self.current["duration"] or pos)

    def start(self, pos=0):
        flt = FILTERS[self.filter][1]
        opts = "-vn" + (f' -af "{flt}"' if flt else "")
        src = discord.FFmpegPCMAudio(
            self.current["stream"],
            before_options=f"-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -ss {int(pos)}",
            options=opts,
        )
        src = discord.PCMVolumeTransformer(src, volume=self.volume)
        self.offset = pos
        self.started = time.monotonic()
        self.paused_at = None
        self.vc.play(src, after=self._after)

    def _after(self, err):
        if self.switching:
            self.switching = False
            return
        asyncio.run_coroutine_threadsafe(self.next(), self.bot.loop)

    async def next(self):
        if self.loop and self.current:
            self.queue.insert(0, self.current)
        if not self.queue:
            self.current = None
            await self.close_card()
            return
        self.current = self.queue.pop(0)
        info = await extract(self.current["webpage_url"])  # رابط جديد لأن روابط البث تنتهي
        self.current["stream"] = info["url"]
        self.start(0)
        await self.send_card()

    # --- card ---
    def wave_file(self):
        c = self.current
        return discord.File(make_wave(c["title"], self.position, c["duration"]), "wave.png")

    def view(self):
        c = self.current
        v = discord.ui.LayoutView(timeout=None)
        text = discord.ui.TextDisplay(
            f"-# 🟣 **NOW PLAYING**\n## {c['title'][:80]}\n{c['uploader']}"
        )
        head = (
            discord.ui.Section(text, accessory=discord.ui.Thumbnail(c["thumb"]))
            if c["thumb"]
            else text
        )
        gallery = discord.ui.MediaGallery(discord.MediaGalleryItem("attachment://wave.png"))
        v.add_item(discord.ui.Container(head, gallery, accent_colour=ACCENT))
        v.add_item(Controls(self))
        v.add_item(FilterRow(self))
        return v

    async def send_card(self):
        await self.close_card()
        self.msg = await self.channel.send(view=self.view(), file=self.wave_file())

    async def close_card(self):
        if self.msg:
            try:
                await self.msg.delete()
            except discord.HTTPException:
                pass
            self.msg = None

    async def refresh(self, inter):
        await inter.response.edit_message(view=self.view(), attachments=[self.wave_file()])


class Controls(discord.ui.ActionRow):
    def __init__(self, p):
        super().__init__()
        self.p = p
        paused = p.paused_at is not None
        self.add_item(btn("🔁", self.on_loop,
                          discord.ButtonStyle.success if p.loop else discord.ButtonStyle.secondary))
        self.add_item(btn("🔉", self.on_vol_down))
        self.add_item(btn("▶️" if paused else "⏸️", self.on_pause, discord.ButtonStyle.primary))
        self.add_item(btn("🔊", self.on_vol_up))
        self.add_item(btn("⏭️", self.on_skip))

    async def guard(self, inter):
        u = inter.user
        if not (u.voice and self.p.vc and u.voice.channel == self.p.vc.channel):
            await inter.response.send_message("لازم تكون معي في نفس الروم الصوتي", ephemeral=True)
            return False
        return True

    async def on_loop(self, inter):
        if await self.guard(inter):
            self.p.loop = not self.p.loop
            await self.p.refresh(inter)

    async def on_vol(self, inter, delta):
        if await self.guard(inter):
            p = self.p
            p.volume = min(1.5, max(0.1, p.volume + delta))
            if p.vc.source:
                p.vc.source.volume = p.volume
            await p.refresh(inter)

    async def on_vol_down(self, inter):
        await self.on_vol(inter, -0.1)

    async def on_vol_up(self, inter):
        await self.on_vol(inter, 0.1)

    async def on_pause(self, inter):
        if not await self.guard(inter):
            return
        p = self.p
        if p.paused_at:
            p.vc.resume()
            p.started += time.monotonic() - p.paused_at
            p.paused_at = None
        else:
            p.vc.pause()
            p.paused_at = time.monotonic()
        await p.refresh(inter)

    async def on_skip(self, inter):
        if await self.guard(inter):
            await inter.response.defer()
            self.p.loop = False
            self.p.vc.stop()


class FilterRow(discord.ui.ActionRow):
    def __init__(self, p):
        super().__init__()
        self.p = p
        opts = [
            discord.SelectOption(label=name, value=key, default=(key == p.filter))
            for key, (name, _) in FILTERS.items()
        ]
        sel = discord.ui.Select(placeholder="Filters ..", options=opts)

        async def cb(inter):
            u = inter.user
            if not (u.voice and p.vc and u.voice.channel == p.vc.channel):
                return await inter.response.send_message("لازم تكون معي في نفس الروم الصوتي", ephemeral=True)
            p.filter = sel.values[0]
            pos = p.position
            p.switching = True
            p.vc.stop()
            p.start(pos)  # يعيد التشغيل من نفس المكان بالفلتر الجديد
            await p.refresh(inter)

        sel.callback = cb
        self.add_item(sel)


# ---------- Bot ----------
class MusicBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=discord.Intents.default())
        self.players = {}

    def player(self, guild):
        if guild.id not in self.players:
            self.players[guild.id] = Player(self, guild)
        return self.players[guild.id]

    async def setup_hook(self):
        await self.tree.sync()
        self.ticker.start()

    @tasks.loop(seconds=5)
    async def ticker(self):
        for p in list(self.players.values()):
            if p.current and p.msg and not p.paused_at:
                try:
                    await p.msg.edit(view=p.view(), attachments=[p.wave_file()])
                except discord.HTTPException:
                    pass


bot = MusicBot()


@bot.tree.command(name="play", description="شغّل أغنية بالاسم أو الرابط")
async def play(inter: discord.Interaction, query: str):
    if not (inter.user.voice and inter.user.voice.channel):
        return await inter.response.send_message("ادخل روم صوتي أول", ephemeral=True)
    await inter.response.defer(ephemeral=True)
    try:
        info = await extract(query)
    except Exception as e:
        return await inter.followup.send(f"ما قدرت أجيب الأغنية: {str(e)[:150]}")
    p = bot.player(inter.guild)
    p.channel = inter.channel
    ch = inter.user.voice.channel
    if not inter.guild.voice_client:
        await ch.connect()
    elif inter.guild.voice_client.channel != ch:
        await inter.guild.voice_client.move_to(ch)
    t = track_from(info)
    p.queue.append(t)
    if p.current is None:
        await p.next()
        await inter.followup.send("🎶 بدأ التشغيل")
    else:
        await inter.followup.send(f"➕ أضفتها للطابور: **{t['title'][:80]}**")


@bot.tree.command(name="stop", description="إيقاف الموسيقى وخروج البوت")
async def stop(inter: discord.Interaction):
    p = bot.player(inter.guild)
    p.queue.clear()
    p.loop = False
    vc = inter.guild.voice_client
    if vc:
        vc.stop()
        await vc.disconnect()
    p.current = None
    await p.close_card()
    await inter.response.send_message("⏹️ تم الإيقاف", ephemeral=True)


# ---------- Keep alive (Render + UptimeRobot) ----------
app = Flask(__name__)


@app.route("/")
def home():
    return "alive"


threading.Thread(
    target=lambda: app.run(host="0.0.0.0", port=int(os.getenv("PORT", 8080))), daemon=True
).start()

bot.run(TOKEN)
