from __future__ import annotations

import asyncio
import functools
import io
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image, ImageChops, ImageDraw

from config import pengaturan

log = logging.getLogger(__name__)

UKURAN_MAKS = 15 * 1024 * 1024
CACHE_TTL = 3600
CACHE_MAKS = 256

# Gabungan avatar + frame: kanvas hasil cuma 256px, jadi sumber gambar tidak
# perlu diunduh 4096px (4096px hanya dipakai untuk link & statistik).
KANVAS = 256
UKURAN_AVATAR = int(KANVAS * 0.78)
OFFSET_AVATAR = (KANVAS - UKURAN_AVATAR) // 2
UNDUH_GABUNG = 512

# Kerja Pillow dijalankan di pool sendiri supaya tidak menghabiskan default
# executor (dipakai juga oleh DNS aiohttp & bagian lain bot).
MAKS_WORKER = 3

_POLA_FRAME = re.compile(r"(?:^|\s)--frame(?=\s|$)", re.IGNORECASE)
_LUT_TRANSPARAN = [255 if v < 128 else 0 for v in range(256)]


def _url_dekorasi(aset_atau_url: discord.Asset | str | None, ukuran: int) -> str | None:
    if aset_atau_url is None:
        return None
    if isinstance(aset_atau_url, discord.Asset):
        return aset_atau_url.with_size(ukuran).url
    # aset_atau_url berupa hash aset dari avatar_decoration_data (mis. "a_6283377a...")
    return (
        f"https://cdn.discordapp.com/avatar-decoration-presets/{aset_atau_url}.png"
        f"?size={ukuran}&passthrough=true"
    )


def _ekstrak_aset_dekorasi(
    raw_payload: object, fallback_asset: discord.Asset | None = None
) -> discord.Asset | str | None:
    
    if isinstance(raw_payload, dict):
        deco_data = raw_payload.get("avatar_decoration_data")
        if isinstance(deco_data, dict):
            asset = deco_data.get("asset")
            if isinstance(asset, str) and asset:
                return asset
    return fallback_asset


@dataclass(frozen=True, slots=True)
class InfoAset:
    warna: int
    lebar: int = 0
    tinggi: int = 0
    animasi: bool = False
    frame: int = 1


@dataclass(frozen=True, slots=True)
class HasilGabung:
    label: str
    data: bytes
    nama_file: str
    info: InfoAset
    link_frame: str


def _info_gagal() -> InfoAset:
    return InfoAset(warna=pengaturan.warna_merah)


def _warna_dominan(img:Image.Image) -> int:
    kecil = img.resize((64, 64), Image.Resampling.NEAREST).convert("RGB")
    r, g, b = kecil.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    return (r << 16) | (g << 8) | b


@functools.cache
def _mask_bulat() -> Image.Image:
    mask = Image.new("L", (UKURAN_AVATAR, UKURAN_AVATAR), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, UKURAN_AVATAR, UKURAN_AVATAR), fill=255)
    return mask


def _detail_aset(info:InfoAset, tipe:str) -> list[str]:
    bagian = ["GIF" if info.animasi else "PNG"]
    
    if tipe == "avatar":
        if info.tinggi:
            bagian.append(f"{info.tinggi}p")
    elif info.lebar and info.tinggi:
        bagian.append(f"{info.lebar}x{info.tinggi}p")
    
    if info.animasi and info.frame > 1:
        bagian.append(f"{info.frame} frames")
    
    return bagian


def _buat_footer_aset(
    tipe: str,
    utama: discord.Asset | None,
    link_u: str | None,
    link_s: str | None,
    info_u: InfoAset | None,
    info_s: InfoAset | None,
) -> str:
    
    if info_u and info_s:
        kiri, kanan = ("Atas", "Bawah") if tipe == "banner" else ("Kiri", "Kanan")
        return (
            f"-# {kiri}: global ({', '.join(_detail_aset(info_u, tipe))})"
            f"  ·  {kanan}: server ({', '.join(_detail_aset(info_s, tipe))})"
        )
    if info_s:
        return f"-# Server: {', '.join(_detail_aset(info_s, tipe))}"
    
    bagian = [f"[Link Utama]({link_u})", *_detail_aset(info_u, tipe)]
    key = getattr(utama, "key", None)
    if key and (tipe == "avatar" or (info_u and info_u.lebar > 500)):
        bagian.append(f"`{key}`")
    return "-# " + "  ·  ".join(bagian)


def _pemisah() -> discord.ui.Separator:
    return discord.ui.Separator(spacing=discord.SeparatorSpacing.small)


def _container_pesan(judul:str, isi:str, warna:int|None=None) -> discord.ui.Container:
    container = (
        discord.ui.Container(accent_color=warna)
        if warna is not None
        else discord.ui.Container()
    )
    container.add_item(discord.ui.TextDisplay(content=judul))
    container.add_item(_pemisah())
    container.add_item(discord.ui.TextDisplay(content=isi))
    return container


def _warna_aksen(
    link_u: str | None,
    link_s: str | None,
    info_u: InfoAset | None,
    info_s: InfoAset | None,
) -> int | None:
    """Dua gambar berdampingan: tanpa aksen. Satu gambar: warna dominannya."""
    
    if link_u and link_s:
        return None
    info = info_u or info_s
    return info.warna if info else None


def _kartu_aset(
    judul: str,
    galeri: list[discord.ui.MediaGallery],
    footer: str,
    warna: int | None = None,
    catatan: str | None = None,
) -> discord.ui.Container:
    """Susunan kartu yang sama untuk semua mode: judul, [catatan], galeri, footer."""
    
    kartu = discord.ui.Container(accent_color=warna)
    kartu.add_item(discord.ui.TextDisplay(content=judul))
    kartu.add_item(_pemisah())
    if catatan:
        kartu.add_item(discord.ui.TextDisplay(content=catatan))
    for g in galeri:
        kartu.add_item(g)
    kartu.add_item(_pemisah())
    kartu.add_item(discord.ui.TextDisplay(content=footer))
    return kartu


class PFP(commands.Cog):
    def __init__(self, bot:commands.Bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[float, InfoAset]] = {}
        self._pool = ThreadPoolExecutor(max_workers=MAKS_WORKER, thread_name_prefix="pfp")
    
    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        return self._session
    
    async def cog_unload(self):
        self._pool.shutdown(wait=False, cancel_futures=True)
        if self._session and not self._session.closed:
            await self._session.close()
    
    def _di_pool(self, fn, *args) -> asyncio.Future:
        return asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)
    
    # ------------------------------------------------------------------
    # Pemrosesan gambar
    # ------------------------------------------------------------------
    @staticmethod
    def _proses(data:bytes) -> InfoAset:
        try:
            with Image.open(io.BytesIO(data)) as img:
                lebar, tinggi = img.size
                frame = getattr(img, "n_frames", 1)
                return InfoAset(_warna_dominan(img), lebar, tinggi, frame > 1, frame)
        
        except (Image.UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
            return _info_gagal()
    
    @staticmethod
    def _gabung_avatar_frame_blocking(
        avatar_bytes: bytes,
        frame_bytes: bytes,
        nama_dasar: str = "avatar_frame",
    ) -> tuple[bytes, str, InfoAset] | None:
        """Gabungkan avatar (dipotong bulat) + frame. None kalau gagal."""
        
        mask = _mask_bulat()
        lanczos, bilinear = Image.Resampling.LANCZOS, Image.Resampling.BILINEAR
        
        def lapisan_avatar(img:Image.Image, resample) -> Image.Image:
            lapisan = img.convert("RGBA").resize((UKURAN_AVATAR, UKURAN_AVATAR), resample)
            lapisan.putalpha(ImageChops.multiply(lapisan.getchannel("A"), mask))
            return lapisan
        
        def kanvas_dari(lapisan:Image.Image) -> Image.Image:
            kanvas = Image.new("RGBA", (KANVAS, KANVAS), (0, 0, 0, 0))
            kanvas.alpha_composite(lapisan, (OFFSET_AVATAR, OFFSET_AVATAR))
            return kanvas
        
        def lapisan_frame(img:Image.Image, resample) -> Image.Image:
            return img.convert("RGBA").resize((KANVAS, KANVAS), resample)
        
        try:
            with (
                Image.open(io.BytesIO(avatar_bytes)) as avatar_img,
                Image.open(io.BytesIO(frame_bytes)) as frame_img,
            ):
                n_avatar = getattr(avatar_img, "n_frames", 1)
                n_frame = getattr(frame_img, "n_frames", 1)
                total = max(n_avatar, n_frame)
                durasi = max(
                    avatar_img.info.get("duration", 40),
                    frame_img.info.get("duration", 40),
                )
                warna = _warna_dominan(avatar_img)
                
                # Lapisan yang tidak beranimasi cukup diproses SEKALI (dulu: di tiap frame).
                dasar_statis = (
                    kanvas_dari(lapisan_avatar(avatar_img, lanczos)) if n_avatar == 1 else None
                )
                frame_statis = lapisan_frame(frame_img, lanczos) if n_frame == 1 else None
                
                def susun(i: int) -> Image.Image:
                    if dasar_statis is not None:
                        kanvas = dasar_statis.copy()
                    else:
                        avatar_img.seek(i % n_avatar)
                        kanvas = kanvas_dari(lapisan_avatar(avatar_img, bilinear))
                    
                    if frame_statis is not None:
                        lapisan = frame_statis
                    else:
                        frame_img.seek(i % n_frame)
                        lapisan = lapisan_frame(frame_img, bilinear)
                    
                    kanvas.alpha_composite(lapisan)
                    return kanvas
                
                keluar = io.BytesIO()
                if total == 1:
                    susun(0).save(keluar, format="PNG")
                    ekstensi = "png"
                else:
                    frames = []
                    for i in range(total):
                        kanvas = susun(i)
                        p_frame = kanvas.convert("P", palette=Image.Palette.ADAPTIVE, colors=255)
                        p_frame.paste(255, kanvas.getchannel("A").point(_LUT_TRANSPARAN))
                        frames.append(p_frame)
                    frames[0].save(
                        keluar,
                        format="GIF",
                        save_all=True,
                        append_images=frames[1:],
                        duration=durasi,
                        loop=0,
                        transparency=255,
                        disposal=2,
                    )
                    ekstensi = "gif"
            
            data = keluar.getvalue()
            # Dibaca ulang dari hasil simpan supaya jumlah frame akurat
            # (Pillow menggabung frame GIF yang identik berurutan).
            info = PFP._proses(data)
            if not info.lebar:
                return None
            # Warna aksen dari avatar, bukan dari kanvas (sudut transparan = hitam).
            return data, f"{nama_dasar}.{ekstensi}", replace(info, warna=warna)
            
        except Exception:
            log.warning("Foto profil: gagal menggabungkan avatar + frame", exc_info=True)
            return None
    
    async def _unduh_bytes(self, url:str) -> bytes | None:
        try:
            async with self.session.get(url) as resp:
                if resp.status != 200:
                    log.debug("Foto profil: HTTP %s untuk %s", resp.status, url)
                    return None
                if resp.content_length and resp.content_length > UKURAN_MAKS:
                    return None
                
                # Dibaca per potongan: berhenti begitu lewat batas, walau tanpa Content-Length.
                buf = bytearray()
                async for potongan in resp.content.iter_chunked(64 * 1024):
                    buf += potongan
                    if len(buf) > UKURAN_MAKS:
                        return None
                return bytes(buf)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.warning("Foto profil: gagal mengunduh %s (%s)", url, e)
        return None
    
    async def _unduh_dan_proses(self, url:str) -> InfoAset:
        data = await self._unduh_bytes(url)
        if not data:
            return _info_gagal()
        return await self._di_pool(self._proses, data)
    
    async def info_aset(self, url: str|None) -> InfoAset | None:
        if not url:
            return None
        
        hit = self._cache.get(url)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        
        info = await self._unduh_dan_proses(url)
        
        if info.lebar:
            if len(self._cache) >= CACHE_MAKS:
                self._cache.pop(next(iter(self._cache)))
            self._cache[url] = (time.monotonic() + CACHE_TTL, info)
        return info
    
    async def _ambil_dekorasi_mentah(
        self, guild: discord.Guild | None, user_id: int
    ) -> tuple[object, object]:
        """Ambil payload mentah user & member untuk membaca avatar_decoration_data."""
        
        coros = [self.bot.http.get_user(user_id)]
        if guild is not None:
            coros.append(self.bot.http.get_member(guild.id, user_id))
        else:
            coros.append(asyncio.sleep(0, result=None))
        
        raw_user, raw_member = await asyncio.gather(*coros, return_exceptions=True)
        return (
            None if isinstance(raw_user, BaseException) else raw_user,
            None if isinstance(raw_member, BaseException) else raw_member,
        )
    
    # ------------------------------------------------------------------
    # Pembuat tampilan
    # ------------------------------------------------------------------
    async def _buat_gabungan(
        self,
        user: discord.User,
        utama: discord.Asset | None,
        server: discord.Asset | None,
        dekorasi_global: discord.Asset | str | None,
        dekorasi_server: discord.Asset | str | None,
        link_u: str | None,
        link_s: str | None,
        jenis_label: str,
    ) -> tuple[discord.ui.Container, list[discord.File]] | None:
        """Avatar + frame (1 atau 2 avatar berdampingan). None kalau gagal."""
        
        rencana: list[tuple[str, discord.Asset, discord.Asset | str, str]] = []
        if utama is not None and dekorasi_global is not None:
            rencana.append(("global", utama, dekorasi_global, "avatar_global_frame"))
        if server is not None and dekorasi_server is not None:
            rencana.append(("server", server, dekorasi_server, "avatar_server_frame"))
        
        if not rencana:
            return None
        
        url_frame_unduh = {
            aset: u
            for _, _, aset, _ in rencana
            if (u := _url_dekorasi(aset, UNDUH_GABUNG)) is not None
        }
        url_unik = list(
            dict.fromkeys(
                [*(aset.with_size(UNDUH_GABUNG).url for _, aset, _, _ in rencana), *url_frame_unduh.values()]
            )
        )
        hasil_unduh = await asyncio.gather(*(self._unduh_bytes(u) for u in url_unik))
        peta_bytes = {u: b for u, b in zip(url_unik, hasil_unduh) if b}
        
        pekerjaan: list[tuple[str, str, str, bytes, bytes]] = []
        for label, avatar_aset, frame_aset, nama in rencana:
            raw_avatar = peta_bytes.get(avatar_aset.with_size(UNDUH_GABUNG).url)
            u_frame = url_frame_unduh.get(frame_aset)
            raw_frame = peta_bytes.get(u_frame) if u_frame else None
            link_f = _url_dekorasi(frame_aset, 4096)
            if raw_avatar and raw_frame and link_f:
                pekerjaan.append((label, nama, link_f, raw_avatar, raw_frame))
        
        if not pekerjaan:
            return None
        
        mentah = await asyncio.gather(
            *(
                self._di_pool(self._gabung_avatar_frame_blocking, raw_a, raw_f, nama)
                for _, nama, _, raw_a, raw_f in pekerjaan
            )
        )
        hasil = [
            HasilGabung(label, *res, link_f)
            for (label, _, link_f, _, _), res in zip(pekerjaan, mentah)
            if res
        ]
        if not hasil:
            return None
        
        if len(hasil) > 1:
            kiri, kanan = hasil
            if kiri.link_frame == kanan.link_frame:
                info_frame = f"[Frame]({kiri.link_frame})"
            else:
                info_frame = (
                    f"[Frame Global]({kiri.link_frame}) · [Frame Server]({kanan.link_frame})"
                )
            footer = (
                f"-# Kiri: {kiri.label} ({', '.join(_detail_aset(kiri.info, 'avatar'))})"
                f"  ·  Kanan: {kanan.label} ({', '.join(_detail_aset(kanan.info, 'avatar'))})"
                f"  ·  {info_frame}"
            )
            warna = None
        else:
            satu = hasil[0]
            sumber_link = link_s if satu.label == "server" else link_u
            footer = "-# " + "  ·  ".join(
                [
                    f"[{satu.label.capitalize()}]({sumber_link})",
                    f"[Frame]({satu.link_frame})",
                    *_detail_aset(satu.info, "avatar"),
                ]
            )
            warna = satu.info.warna if satu.info.lebar else None
        
        galeri = discord.ui.MediaGallery(
            *(discord.MediaGalleryItem(f"attachment://{h.nama_file}") for h in hasil)
        )
        container = _kartu_aset(
            f"## {jenis_label} + Frame si {user.mention}", [galeri], footer, warna
        )
        files = [discord.File(io.BytesIO(h.data), filename=h.nama_file) for h in hasil]
        return container, files
    
    async def buat_container(
        self,
        user: discord.User,
        member: discord.Member | None,
        tipe: str,
        pakai_frame: bool = False,
        guild: discord.Guild | None = None,
    ) -> tuple[discord.ui.Container, list[discord.File]]:
        
        if tipe == "avatar":
            utama = user.avatar or user.default_avatar
            server = member.guild_avatar if member else None
            jenis_label = "Foto Profilnya"
        else:
            utama = getattr(user, "banner", None)
            server = getattr(member, "guild_banner", None)
            jenis_label = "Foto Sampulnya"
        
        if utama is None and server is None:
            accent = getattr(user, "accent_color", None)
            if accent:
                hex_str = f"#{accent.value:06X}"
                return (
                    _container_pesan(
                        "## Banner Tidak Ada",
                        f"{user.mention} tidak punya gambar banner, tetapi menggunakan warna solid **{hex_str}**.",
                        warna=accent.value,
                    ),
                    [],
                )
            return (
                _container_pesan(
                    "## Banner Tidak Ada",
                    f"{user.mention} tidak memiliki banner custom maupun warna aksen.",
                ),
                [],
            )
        
        link_u = utama.with_size(4096).url if utama is not None else None
        link_s = server.with_size(4096).url if server is not None else None
        
        # Mode gabungan avatar + avatar decoration. Dicek SEBELUM statistik gambar:
        # kalau berhasil, statistik 4096px tidak pernah dibutuhkan (dulu tetap diunduh).
        catatan = None
        if tipe == "avatar" and pakai_frame:
            raw_user, raw_member = await self._ambil_dekorasi_mentah(
                guild or (member.guild if member else None),
                user.id,
            )
            dekorasi_global = _ekstrak_aset_dekorasi(
                raw_user, getattr(user, "avatar_decoration", None)
            )
            dekorasi_server = _ekstrak_aset_dekorasi(
                raw_member, getattr(member, "avatar_decoration", None) if member else None
            )
            # Jika member tidak punya dekorasi khusus server, gunakan dekorasi global untuk avatar server.
            dekorasi_efektif_server = dekorasi_server or dekorasi_global
            
            if dekorasi_global or dekorasi_efektif_server:
                gabungan = await self._buat_gabungan(
                    user,
                    utama,
                    server,
                    dekorasi_global,
                    dekorasi_efektif_server,
                    link_u,
                    link_s,
                    jenis_label,
                )
                if gabungan:
                    return gabungan
                catatan = f"-# Gagal menggabungkan frame avatar {user.mention}, menampilkan foto profil biasa."
            else:
                catatan = f"-# {user.mention} tidak sedang memakai frame/dekorasi avatar, menampilkan foto profil biasa."
        
        info_u, info_s = await asyncio.gather(self.info_aset(link_u), self.info_aset(link_s))
        
        items = [discord.MediaGalleryItem(link) for link in (link_u, link_s) if link]
        if tipe == "banner" and len(items) > 1:
            galeri = [discord.ui.MediaGallery(item) for item in items]
        else:
            galeri = [discord.ui.MediaGallery(*items)]
        
        container = _kartu_aset(
            f"## {jenis_label} si {user.mention}",
            galeri,
            _buat_footer_aset(tipe, utama, link_u, link_s, info_u, info_s),
            warna=_warna_aksen(link_u, link_s, info_u, info_s),
            catatan=catatan,
        )
        return container, []
    
    # ------------------------------------------------------------------
    # Helper command
    # ------------------------------------------------------------------
    async def _putuskan_user_dan_member(
        self,
        target: discord.Member | discord.User | None,
        ctx: commands.Context,
        perlu_banner: bool,
    ) -> tuple[discord.User, discord.Member | None]:
        
        target_obj = target or ctx.author
        member_obj = (
            target_obj
            if isinstance(target_obj, discord.Member)
            else (ctx.guild.get_member(target_obj.id) if ctx.guild else None)
        )
        
        if isinstance(target_obj, discord.User):
            user_obj = target_obj
        else:
            user_obj = getattr(target_obj, "_user", target_obj)
        
        if perlu_banner and getattr(user_obj, "banner", None) is None:
            try:
                user_obj = await self.bot.fetch_user(target_obj.id)
            except discord.HTTPException:
                pass
        
        return user_obj, member_obj
    
    async def _jalankan_kirim(
        self,
        ctx: commands.Context,
        target: discord.Member | discord.User | None,
        tipe: str,
        pakai_frame: bool = False,
    ):
        user_obj, member_obj = await self._putuskan_user_dan_member(
            target,
            ctx,
            perlu_banner=(tipe == "banner"),
        )
        container, lampiran_files = await self.buat_container(
            user_obj,
            member_obj,
            tipe,
            pakai_frame=pakai_frame,
            guild=ctx.guild,
        )
        
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(container)
        
        if lampiran_files:
            await ctx.reply(
                files=lampiran_files,
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            await ctx.reply(view=view, allowed_mentions=discord.AllowedMentions.none())
    
    async def _kirim(
        self,
        ctx: commands.Context,
        target: discord.Member | discord.User | None,
        tipe: str,
        pakai_frame: bool = False,
    ):
        if ctx.interaction is not None:
            await ctx.defer()
            await self._jalankan_kirim(ctx, target, tipe, pakai_frame=pakai_frame)
        else:
            async with ctx.typing():
                await self._jalankan_kirim(ctx, target, tipe, pakai_frame=pakai_frame)
    
    async def _urai_argumen_prefix(
        self, ctx: commands.Context, raw_args: str | None
    ) -> tuple[discord.Member | discord.User | None, bool]:
        if not raw_args or not raw_args.strip():
            return None, False
        
        teks = raw_args.strip()
        pakai_frame = bool(_POLA_FRAME.search(teks))
        sisa = _POLA_FRAME.sub(" ", teks).strip()
        
        if not sisa:
            return None, pakai_frame
        
        try:
            user_atau_member = await commands.MemberConverter().convert(ctx, sisa)
        except commands.MemberNotFound:
            user_atau_member = await commands.UserConverter().convert(ctx, sisa)
        
        return user_atau_member, pakai_frame
    
    # ------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------
    @commands.hybrid_command(
        name="avatar",
        description="Nampilin foto profil orang.",
        aliases=["pfp", "pp", "icon"],
    )
    @app_commands.describe(
        member="Member atau user yang mau diliat foto profilnya (opsional)",
        frame="Gabungkan dengan frame/dekorasi avatar jika ada",
    )
    @app_commands.choices(
        frame=[app_commands.Choice(name="True", value="true")]
    )
    async def avatar(
        self,
        ctx: commands.Context,
        member: discord.Member | discord.User | None = None,
        frame: app_commands.Choice[str] | None = None,
        *,
        extra_args: str | None = None,
    ):
        if ctx.interaction is None:
            if member is not None:
                # Sudah dikonversi discord.py: jangan diresolusi ulang lewat ID
                # (untuk user di luar server itu bisa memicu 2-3 panggilan API).
                target_resolved = member
                pakai_frame = bool(_POLA_FRAME.search(extra_args or ""))
            else:
                target_resolved, pakai_frame = await self._urai_argumen_prefix(ctx, extra_args)
            await self._kirim(ctx, target_resolved, "avatar", pakai_frame=pakai_frame)
        else:
            pakai_frame = frame is not None and frame.value == "true"
            await self._kirim(ctx, member, "avatar", pakai_frame=pakai_frame)
    
    @commands.hybrid_command(
        name="banner",
        description="Nampilin foto sampul/banner profil orang.",
        aliases=["bn"],
    )
    @app_commands.describe(member="Member atau user yang mau diliat bannernya (opsional)")
    async def banner(self, ctx: commands.Context, member: discord.Member | discord.User = None):
        await self._kirim(ctx, member, "banner")
    
    # ------------------------------------------------------------------
    # Error handler (berlaku untuk semua command di cog ini)
    # ------------------------------------------------------------------
    async def cog_command_error(self, ctx: commands.Context, error: Exception):
        while hasattr(error, "original"):
            error = error.original
        
        if isinstance(error, commands.MemberNotFound):
            judul = "❌ Member tidak ditemukan"
            pesan = "Pastikan nama, ID, atau @mention sudah benar."
        elif isinstance(error, commands.UserNotFound):
            judul = "❌ User tidak ditemukan"
            pesan = f"User `{error.argument}` tidak ditemukan. Coba lagi."
        elif isinstance(error, commands.BadUnionArgument):
            judul = "❌ User tidak ditemukan"
            pesan = "Pastikan nama, ID, atau @mention sudah benar."
        else:
            log.error(
                "Error tak terduga di command %s",
                ctx.command,
                exc_info=(type(error), error, error.__traceback__),
            )
            judul = "❌ Terjadi Kesalahan"
            pesan = "Ada error internal. Coba lagi sebentar lagi ya."
        
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(_container_pesan(f"### {judul}", pesan, warna=pengaturan.warna_merah))
        
        try:
            await ctx.reply(view=view)
        except discord.HTTPException:
            await ctx.reply(f"**{judul}**\n{pesan}")


async def setup(bot: commands.Bot):
    await bot.add_cog(PFP(bot))