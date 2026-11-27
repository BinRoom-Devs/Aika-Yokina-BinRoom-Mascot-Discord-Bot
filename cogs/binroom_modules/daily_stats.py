import asyncio
import collections
import re
from datetime import UTC, datetime, time, timedelta, timezone

import discord
from discord.ext import commands, tasks

import database
from config import pengaturan

ID_CHANNEL_LOG = int(pengaturan.id_channel_logging) if pengaturan.id_channel_logging else 0
WIB = timezone(timedelta(hours=7))

HARI_INDONESIA = {
    "Monday": "Senin", "Tuesday": "Selasa", "Wednesday": "Rabu",
    "Thursday": "Kamis", "Friday": "Jumat", "Saturday": "Sabtu", "Sunday": "Minggu"
}

BULAN_INDONESIA = {
    1: "Januari", 2: "Februari", 3: "Maret", 4: "April", 5: "Mei", 6: "Juni",
    7: "Juli", 8: "Agustus", 9: "September", 10: "Oktober", 11: "November", 12: "Desember"
}


class StatistikHarian(commands.Cog):
    def __init__(self, bot:commands.Bot):
        self.bot = bot
        self.data_stats = self._default_stats()
        self.vc_join_times: dict[int, datetime] = {}
        self.tanggal_aktif: str = datetime.now(WIB).strftime("%Y-%m-%d")
        self._tanggal_laporan_tertunda: str | None = None
        self._lock_pergantian = asyncio.Lock()
    
    async def cog_load(self):
        await self._muat_statistik()
        self.tugas_laporan_harian.start()
        self.tugas_simpan_periodik.start()
    
    def cog_unload(self):
        self.tugas_laporan_harian.cancel()
        self.tugas_simpan_periodik.cancel()
    
    def _default_stats(self) -> dict:
        return {
            # field 1: aktivitas chat
            "pesan_dikirim": 0,
            "pesan_dihapus": 0,
            "pesan_diedit": 0,
            "media_dikirim": 0,
            
            # field 2: reaction & emoji
            "emoji_digunakan": collections.Counter(),
            "reaction_ditambahkan": 0,
            
            # field 3: keanggotaan
            "member_bergabung": 0,
            "member_keluar": 0,
            "member_diban": 0,
            "member_timeout": 0,
            "member_ubah_username": 0,
            "member_ubah_foto_profil": 0,
            "member_ubah_foto_sampul": 0,
            "member_ubah_nickname": 0,
            "member_berganti_role": 0,
            "member_boost_server": 0,
            
            # field 4: aktivitas voice
            "vc_bergabung": 0,
            "vc_keluar": 0,
            "vc_durasi_total": 0,
            "vc_jumlah_sesi": 0,
            "vc_share_screen": 0,
            
            # field 5: pengaturan server
            "channel_dibuat": 0,
            "channel_nama_diubah": 0,
            "channel_dihapus": 0,
            "role_dibuat": 0,
            "role_pengaturan_diubah": 0,
            "server_nama_diubah": 0,
            "server_foto_diubah": 0,
            "server_sampul_diubah": 0,
            "webhook_diubah": 0,
            "integrasi_dibuat": 0,
            "emoji_ditambahkan": 0,
            "emoji_dihapus": 0,
            "thread_dibuat": 0,
            "thread_dihapus": 0,
            "thread_diarsipkan": 0,
            "thread_nama_diubah": 0,
            "event_dibuat": 0,
            "event_dibatalkan": 0,
        }
    
    def _sinkronkan_member_vc_aktif(self):
        """Nyatatin waktu join buat member yg udah di vc pas bot baru hidup"""
        sekarang = datetime.now(UTC)
        for guild in self.bot.guilds:
            for vc in guild.voice_channels:
                for member in vc.members:
                    if not member.bot and member.id not in self.vc_join_times:
                        self.vc_join_times[member.id] = sekarang
    
    def _flush_durasi_vc_aktif(self):
        """Ngitung durasi VC buat member yg masih di VC sebelum laporannya dibuat/di-reset."""
        sekarang = datetime.now(UTC)
        for user_id, waktu_join in list(self.vc_join_times.items()):
            durasi = int((sekarang - waktu_join).total_seconds())
            if durasi > 0:
                self.catat_durasi_vc(durasi)
            self.vc_join_times[user_id] = sekarang
    
    async def _simpan_statistik_async(self):
        try:
            hari_ini = datetime.now(WIB).strftime("%Y-%m-%d")
            if self._tanggal_laporan_tertunda is None and hari_ini != self.tanggal_aktif:
                await self._proses_pergantian_hari(self.tanggal_aktif)
                return
            
            await database.save_daily_stats(self.data_stats, self.tanggal_aktif)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ [Aika] Database Daily Stats: gagal menyimpan ({e})", flush=True)
    
    async def _muat_statistik(self):
        try:
            loaded_data, tanggal_db = await database.get_daily_stats()
            hari_ini = datetime.now(WIB).strftime("%Y-%m-%d")
            
            if not tanggal_db:
                print(
                    "🔄 [Daily Stats] Tanggal DB kosong/tidak ditemukan. Menginisialisasi ulang statistik hari ini...",
                    flush=True
                )
                await self._reset_statistik(hari_ini)
                return
            
            if "emoji_digunakan" in loaded_data and isinstance(loaded_data["emoji_digunakan"], dict):
                loaded_data["emoji_digunakan"] = collections.Counter(loaded_data["emoji_digunakan"])
            
            for key, val in loaded_data.items():
                if key in self.data_stats:
                    self.data_stats[key] = val
            
            if tanggal_db != hari_ini:
                print(
                    f"🔄 [Daily Stats] Tanggal DB ({tanggal_db}) berbeda dengan hari ini ({hari_ini}). "
                    "Menjadwalkan pengiriman laporan tertunda & reset saat bot siap...",
                    flush=True
                )
                self.tanggal_aktif = tanggal_db
                self._tanggal_laporan_tertunda = tanggal_db
            else:
                self.tanggal_aktif = hari_ini
        
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ [SQLite] Daily Stats: gagal memuat ({e})", flush=True)
    
    async def _reset_statistik(self, tanggal_baru:str|None=None):
        hari_baru = tanggal_baru or datetime.now(WIB).strftime("%Y-%m-%d")
        self.data_stats = self._default_stats()
        self.tanggal_aktif = hari_baru
        
        sekarang = datetime.now(UTC)
        for user_id in self.vc_join_times:
            self.vc_join_times[user_id] = sekarang
        
        try:
            await database.reset_daily_stats(hari_baru)
            await database.save_daily_stats(self.data_stats, hari_baru)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ [SQLite] Database Daily Stats: gagal reset ({e})", flush=True)
    
    async def _kirim_laporan_harian(self, tanggal_ref:datetime) -> bool:
        if not ID_CHANNEL_LOG:
            print("⚠️ [Daily Stats] ID_CHANNEL_LOG belum diatur di config.", flush=True)
            return False
        
        self._flush_durasi_vc_aktif()
        terkirim = False
        
        channel = self.bot.get_channel(ID_CHANNEL_LOG)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(ID_CHANNEL_LOG)
            except discord.HTTPException as e:
                print(f"⚠️ [Daily Stats] Gagal fetch channel logging {ID_CHANNEL_LOG}: {e}", flush=True)
                return False
        
        if isinstance(channel, discord.abc.Messageable):
            guild = getattr(channel, "guild", None)
            container = self._buat_container_laporan(guild, tanggal_ref)
            if container.children:
                try:
                    view = discord.ui.LayoutView()
                    view.add_item(container)
                    await channel.send(view=view)
                    terkirim = True
                    print(
                        f"✅ [Daily Stats] Laporan harian ({tanggal_ref.strftime('%Y-%m-%d')}) "
                        f"berhasil dikirim ke #{getattr(channel, 'name', ID_CHANNEL_LOG)}.",
                        flush=True
                    )
                except discord.HTTPException as e:
                    print(
                        f"⚠️ [Daily Stats] Gagal mengirim laporan ke #{getattr(channel, 'name', ID_CHANNEL_LOG)}: {e}",
                        flush=True
                    )
        return terkirim
    
    async def _proses_pergantian_hari(self, tanggal_laporan_str:str):
        """Ngirim laporan kalo hari udah lewat trus nge-reset statistiknya."""
        async with self._lock_pergantian:
            hari_ini = datetime.now(WIB).strftime("%Y-%m-%d")
            
            if self._tanggal_laporan_tertunda is None and self.tanggal_aktif == hari_ini:
                return
            
            try:
                dt_laporan = datetime.strptime(tanggal_laporan_str, "%Y-%m-%d").replace(tzinfo=WIB)
            except ValueError:
                dt_laporan = datetime.now(WIB) - timedelta(days=1)
            
            print(f"🔄 [Daily Stats] Memproses laporan harian untuk tanggal {tanggal_laporan_str}...", flush=True)
            try:
                await self._kirim_laporan_harian(dt_laporan)
            except Exception as e:  # noqa: BLE001
                print(f"⚠️ [Daily Stats] Error tak terduga saat mengirim laporan: {e}", flush=True)
            finally:
                self._tanggal_laporan_tertunda = None
                await self._reset_statistik(hari_ini)
    
    async def _pastikan_hari_aktif(self):
        """Memastikan kalo statistik lgsg ke-update kalo udah keesokan harinya"""
        if self._tanggal_laporan_tertunda is not None or self._lock_pergantian.locked():
            return
        hari_ini = datetime.now(WIB).strftime("%Y-%m-%d")
        if hari_ini != self.tanggal_aktif:
            await self._proses_pergantian_hari(self.tanggal_aktif)
    
    def _tambah_stat(self, key: str, value: int = 1):
        self.data_stats[key] += value
    
    @staticmethod
    def format_durasi(detik: int) -> str:
        detik = max(int(detik), 0)
        menit, s = divmod(detik, 60)
        jam, m = divmod(menit, 60)
        if jam > 0:
            return f"{jam} jam {m} menit" if m > 0 else f"{jam} jam"
        elif m > 0:
            return f"{m} menit {s} detik" if s > 0 else f"{m} menit"
        else:
            return f"{s} detik"
    
    def _buat_container_laporan(self, guild: discord.Guild | None, tanggal_ref: datetime) -> discord.ui.Container:
        hari_str = HARI_INDONESIA.get(tanggal_ref.strftime("%A"), tanggal_ref.strftime("%A"))
        tgl_str = tanggal_ref.strftime("%d")
        bulan_str = BULAN_INDONESIA.get(tanggal_ref.month, tanggal_ref.strftime("%B"))
        tahun_str = tanggal_ref.strftime("%Y")
        
        container = discord.ui.Container(accent_color=pengaturan.warna_aika)
        
        judul = f"## 📄 Laporan Harian Statistik Server\n(Edisi {hari_str}, {tgl_str} {bulan_str} {tahun_str})"
        container.add_item(discord.ui.TextDisplay(content=judul))
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
        
        icon_url = guild.icon.url if guild and guild.icon else None
        blok_kategori: list[str] = []
        
        # bagian 1: aktivitas chat
        poin_f1 = []
        if self.data_stats["pesan_dikirim"] > 0:
            poin_f1.append(f"• 💬 {self.data_stats['pesan_dikirim']} pesan dikirim")
        if self.data_stats["pesan_dihapus"] > 0:
            poin_f1.append(f"• 🗑️ {self.data_stats['pesan_dihapus']} pesan dihapus")
        if self.data_stats["pesan_diedit"] > 0:
            poin_f1.append(f"• ✏️ {self.data_stats['pesan_diedit']} pesan diedit")
        if self.data_stats["media_dikirim"] > 0:
            poin_f1.append(f"• 📃 {self.data_stats['media_dikirim']} media/attachment dikirim")
        
        if poin_f1:
            blok_kategori.append("### Aktivitas chat:\n" + "\n".join(poin_f1))
        
        # bagian 2: reaction & emoji
        poin_f2 = []
        total_emoji = sum(self.data_stats["emoji_digunakan"].values())
        if total_emoji > 0:
            poin_f2.append(f"• 🟡 {total_emoji} emoji digunakan")
            top_emoji, top_count = self.data_stats["emoji_digunakan"].most_common(1)[0]
            poin_f2.append(f"• {top_emoji} paling banyak digunakan ({top_count}x)")
        if self.data_stats["reaction_ditambahkan"] > 0:
            poin_f2.append(f"• 🟡 {self.data_stats['reaction_ditambahkan']} reaction ditambahkan")
        
        if poin_f2:
            blok_kategori.append("### Reaction dan emoji:\n" + "\n".join(poin_f2))
        
        # bagian 3: keanggotaan
        poin_f3 = []
        if self.data_stats["member_bergabung"] > 0:
            poin_f3.append(f"• 📥 {self.data_stats['member_bergabung']} member bergabung")
        if self.data_stats["member_keluar"] > 0:
            poin_f3.append(f"• 📤 {self.data_stats['member_keluar']} member keluar")
        if self.data_stats["member_diban"] > 0:
            poin_f3.append(f"• 🔨 {self.data_stats['member_diban']} member di-ban")
        if self.data_stats["member_timeout"] > 0:
            poin_f3.append(f"• ⏱️ {self.data_stats['member_timeout']} member di-timeout")
        if self.data_stats["member_ubah_username"] > 0:
            poin_f3.append(f"• 🪪 {self.data_stats['member_ubah_username']} member mengubah username")
        if self.data_stats["member_ubah_foto_profil"] > 0:
            poin_f3.append(f"• 🎭 {self.data_stats['member_ubah_foto_profil']} member mengubah foto profil")
        if self.data_stats["member_ubah_foto_sampul"] > 0:
            poin_f3.append(f"• 🖼️ {self.data_stats['member_ubah_foto_sampul']} member mengubah foto sampul")
        if self.data_stats["member_ubah_nickname"] > 0:
            poin_f3.append(f"• 🏷️ {self.data_stats['member_ubah_nickname']} member berganti nickname")
        if self.data_stats["member_berganti_role"] > 0:
            poin_f3.append(f"• 👤 {self.data_stats['member_berganti_role']} member berganti role")
        if self.data_stats["member_boost_server"] > 0:
            poin_f3.append(f"• 💎 {self.data_stats['member_boost_server']} member mem-boost server")
        
        if poin_f3:
            blok_kategori.append("### Keanggotaan:\n" + "\n".join(poin_f3))
        
        # bagian 4: aktivitas voice
        poin_f4 = []
        if self.data_stats["vc_bergabung"] > 0:
            poin_f4.append(f"• 📥 {self.data_stats['vc_bergabung']} kali member bergabung di VC")
        if self.data_stats["vc_keluar"] > 0:
            poin_f4.append(f"• 📤 {self.data_stats['vc_keluar']} kali member keluar dari VC")
        if self.data_stats["vc_jumlah_sesi"] > 0:
            rata_rata = self.data_stats["vc_durasi_total"] // self.data_stats["vc_jumlah_sesi"]
            poin_f4.append(f"• 🕒 {self.format_durasi(rata_rata)} rata-rata waktu sesi dalam VC")
        if self.data_stats["vc_share_screen"] > 0:
            poin_f4.append(f"• 🖥️ {self.data_stats['vc_share_screen']} kali share screen di VC")
        
        if poin_f4:
            blok_kategori.append("### Aktivitas voice:\n" + "\n".join(poin_f4))
        
        # bagian 5: aktivitas server
        poin_f5 = []
        if self.data_stats["channel_dibuat"] > 0:
            poin_f5.append(f"• #️⃣ {self.data_stats['channel_dibuat']} channel dibuat")
        if self.data_stats["channel_nama_diubah"] > 0:
            poin_f5.append(f"• ✏️ {self.data_stats['channel_nama_diubah']} nama channel diubah")
        if self.data_stats["channel_dihapus"] > 0:
            poin_f5.append(f"• 🗑️ {self.data_stats['channel_dihapus']} channel dihapus")
        if self.data_stats["role_dibuat"] > 0:
            poin_f5.append(f"• ➕ {self.data_stats['role_dibuat']} role dibuat")
        if self.data_stats["role_pengaturan_diubah"] > 0:
            poin_f5.append(f"• ⚙️ {self.data_stats['role_pengaturan_diubah']} pengaturan role diubah")
        if self.data_stats["server_nama_diubah"] > 0:
            poin_f5.append(f"• 🏷️ {self.data_stats['server_nama_diubah']} nama server diubah")
        if self.data_stats["server_foto_diubah"] > 0:
            poin_f5.append(f"• 🖼 {self.data_stats['server_foto_diubah']} foto server diubah")
        if self.data_stats["server_sampul_diubah"] > 0:
            poin_f5.append(f"• 🎨 {self.data_stats['server_sampul_diubah']} foto sampul server diubah")
        if self.data_stats["webhook_diubah"] > 0:
            poin_f5.append(f"• 🪝 {self.data_stats['webhook_diubah']} perubahan webhook channel")
        if self.data_stats["integrasi_dibuat"] > 0:
            poin_f5.append(f"• 🔌 {self.data_stats['integrasi_dibuat']} integrasi aplikasi dibuat")
        if self.data_stats["emoji_ditambahkan"] > 0:
            poin_f5.append(f"• 😀 {self.data_stats['emoji_ditambahkan']} emoji ditambahkan")
        if self.data_stats["emoji_dihapus"] > 0:
            poin_f5.append(f"• 🚫 {self.data_stats['emoji_dihapus']} emoji dihapus")
        if self.data_stats["thread_dibuat"] > 0:
            poin_f5.append(f"• 🧵 {self.data_stats['thread_dibuat']} thread dibuat")
        if self.data_stats["thread_dihapus"] > 0:
            poin_f5.append(f"• 🗑️ {self.data_stats['thread_dihapus']} thread dihapus")
        if self.data_stats["thread_diarsipkan"] > 0:
            poin_f5.append(f"• 📦 {self.data_stats['thread_diarsipkan']} thread diarsipkan")
        if self.data_stats["thread_nama_diubah"] > 0:
            poin_f5.append(f"• ✏️ {self.data_stats['thread_nama_diubah']} nama thread diubah")
        if self.data_stats["event_dibuat"] > 0:
            poin_f5.append(f"• 📅 {self.data_stats['event_dibuat']} event server dibuat")
        if self.data_stats["event_dibatalkan"] > 0:
            poin_f5.append(f"• ❌ {self.data_stats['event_dibatalkan']} event server dibatalkan")
        
        if poin_f5:
            blok_kategori.append("### Pengaturan server:\n" + "\n".join(poin_f5))
        
        if not blok_kategori:
            container.add_item(discord.ui.TextDisplay(content="Belum ada aktivitas yang tercatat untuk periode ini."))
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        else:
            if len(blok_kategori) > 3:
                blok_kategori = blok_kategori[:2] + ["\n\n".join(blok_kategori[2:])]
            
            for idx, isi_blok in enumerate(blok_kategori):
                teks_item = discord.ui.TextDisplay(content=isi_blok)
                if idx == 0 and icon_url:
                    container.add_item(discord.ui.Section(
                        teks_item,
                        accessory=discord.ui.Thumbnail(media=icon_url)
                    ))
                else:
                    container.add_item(teks_item)
                container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        
        container.add_item(
            discord.ui.TextDisplay(
                content="-# Data ini dilaporkan kepada para admin server melalui channel logging dan aman bersama kami."
            )
        )
        
        return container
    
    # ==========================================
    # LISTENERS
    # ==========================================
    @commands.Cog.listener()
    async def on_message(self, message:discord.Message):
        if not message.guild or message.author.bot:
            return
        
        #if message.channel.id in config.pengaturan.id_channel_pengecualian_streak_nimbrung:
        #    return

        await self._pastikan_hari_aktif()
        
        self.data_stats["pesan_dikirim"] += 1
        if message.attachments:
            self.data_stats["media_dikirim"] += len(message.attachments)
        
        if message.content:
            emoji_kustom = re.findall(r"<(a?:\w+:\d+)>", message.content)
            for raw_emoji in emoji_kustom:
                self.data_stats["emoji_digunakan"][f"<{raw_emoji}>"] += 1
    
    @commands.Cog.listener()
    async def on_message_delete(self, message:discord.Message):
        if message.guild and not message.author.bot:
            self._tambah_stat("pesan_dihapus")
    
    @commands.Cog.listener()
    async def on_bulk_message_delete(self, messages:list[discord.Message]):
        if messages and messages[0].guild:
            pesan_member = [m for m in messages if not m.author.bot]
            if pesan_member:
                self._tambah_stat("pesan_dihapus", len(pesan_member))
    
    @commands.Cog.listener()
    async def on_message_edit(self, before:discord.Message, after:discord.Message):
        if before.guild and not before.author.bot and before.content != after.content:
            self._tambah_stat("pesan_diedit")
    
    @commands.Cog.listener()
    async def on_reaction_add(self, reaction:discord.Reaction, user:discord.User|discord.Member):
        if reaction.message.guild and not user.bot:
            self.data_stats["reaction_ditambahkan"] += 1
            if isinstance(reaction.emoji, (discord.Emoji, discord.PartialEmoji)):
                self.data_stats["emoji_digunakan"][str(reaction.emoji)] += 1
    
    @commands.Cog.listener()
    async def on_member_join(self, member:discord.Member):
        if not member.bot:
            self._tambah_stat("member_bergabung")
    
    @commands.Cog.listener()
    async def on_member_remove(self, member:discord.Member):
        if not member.bot:
            self._tambah_stat("member_keluar")
    
    @commands.Cog.listener()
    async def on_member_ban(self, guild:discord.Guild, user:discord.User|discord.Member):
        if not user.bot:
            self._tambah_stat("member_diban")
    
    @commands.Cog.listener()
    async def on_user_update(self, before:discord.User, after:discord.User):
        if before.bot:
            return
        if before.name != after.name:
            self._tambah_stat("member_ubah_username")
        if before.avatar != after.avatar:
            self._tambah_stat("member_ubah_foto_profil")
    
    @commands.Cog.listener()
    async def on_member_update(self, before:discord.Member, after:discord.Member):
        if before.bot:
            return
        if before.guild_avatar != after.guild_avatar:
            self.data_stats["member_ubah_foto_profil"] += 1
        if before.guild_banner != after.guild_banner:
            self.data_stats["member_ubah_foto_sampul"] += 1
        if before.nick != after.nick:
            self.data_stats["member_ubah_nickname"] += 1
        if before.roles != after.roles:
            self.data_stats["member_berganti_role"] += 1
        if (
            before.timed_out_until != after.timed_out_until
            and after.timed_out_until is not None
            and after.timed_out_until > datetime.now(UTC)
        ):
            self.data_stats["member_timeout"] += 1
        if before.premium_since is None and after.premium_since is not None:
            self.data_stats["member_boost_server"] += 1
    
    @commands.Cog.listener()
    async def on_voice_state_update(self, member:discord.Member, before:discord.VoiceState, after:discord.VoiceState):
        if member.bot:
            return
        
        sekarang = datetime.now(UTC)
        
        if before.channel != after.channel:
            # member masuk vc
            if before.channel is None and after.channel is not None:
                self.data_stats["vc_bergabung"] += 1
                self.vc_join_times[member.id] = sekarang
            
            # member keluar vc
            elif after.channel is None and before.channel is not None:
                self.data_stats["vc_keluar"] += 1
                waktu_join = self.vc_join_times.pop(member.id, None)
                if waktu_join:
                    durasi = int((sekarang - waktu_join).total_seconds())
                    self.catat_durasi_vc(durasi)
        
        if before.self_stream != after.self_stream and after.self_stream:
            self.data_stats["vc_share_screen"] += 1
    
    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel:discord.abc.GuildChannel):
        self._tambah_stat("channel_dibuat")
    
    @commands.Cog.listener()
    async def on_guild_channel_update(self, before:discord.abc.GuildChannel, after:discord.abc.GuildChannel):
        if before.name != after.name:
            self._tambah_stat("channel_nama_diubah")
    
    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel:discord.abc.GuildChannel):
        self._tambah_stat("channel_dihapus")
    
    @commands.Cog.listener()
    async def on_guild_role_create(self, role:discord.Role):
        self._tambah_stat("role_dibuat")
    
    @commands.Cog.listener()
    async def on_guild_role_update(self, before:discord.Role, after:discord.Role):
        if before.permissions != after.permissions or before.name != after.name or before.color != after.color:
            self._tambah_stat("role_pengaturan_diubah")
    
    @commands.Cog.listener()
    async def on_guild_update(self, before:discord.Guild, after:discord.Guild):
        if before.name != after.name:
            self.data_stats["server_nama_diubah"] += 1
        if before.icon != after.icon:
            self.data_stats["server_foto_diubah"] += 1
        if before.banner != after.banner:
            self.data_stats["server_sampul_diubah"] += 1
    
    @commands.Cog.listener()
    async def on_webhooks_update(self, channel:discord.abc.GuildChannel):
        self._tambah_stat("webhook_diubah")
    
    @commands.Cog.listener()
    async def on_integration_create(self, integration:discord.Integration):
        self._tambah_stat("integrasi_dibuat")
    
    @commands.Cog.listener()
    async def on_guild_emojis_update(self, guild:discord.Guild, before:list[discord.Emoji], after:list[discord.Emoji]):
        if len(after) > len(before):
            self._tambah_stat("emoji_ditambahkan", len(after) - len(before))
        elif len(before) > len(after):
            self._tambah_stat("emoji_dihapus", len(before) - len(after))
    
    @commands.Cog.listener()
    async def on_thread_create(self, thread:discord.Thread):
        self._tambah_stat("thread_dibuat")
    
    @commands.Cog.listener()
    async def on_thread_delete(self, thread:discord.Thread):
        self._tambah_stat("thread_dihapus")
    
    @commands.Cog.listener()
    async def on_thread_update(self, before:discord.Thread, after:discord.Thread):
        if before.archived != after.archived and after.archived:
            self.data_stats["thread_diarsipkan"] += 1
        if before.name != after.name:
            self.data_stats["thread_nama_diubah"] += 1
    
    @commands.Cog.listener()
    async def on_scheduled_event_create(self, event:discord.ScheduledEvent):
        self._tambah_stat("event_dibuat")
    
    @commands.Cog.listener()
    async def on_scheduled_event_delete(self, event:discord.ScheduledEvent):
        self._tambah_stat("event_dibatalkan")
    
    def catat_durasi_vc(self, detik: int):
        self.data_stats["vc_durasi_total"] += detik
        self.data_stats["vc_jumlah_sesi"] += 1
    
    # ==========================================
    # COMMAND DAN BAGIAN2 OTOMATIS
    # ==========================================
    @commands.command(
        name="binroom-stats",
        description="Menampilkan statistik server dalam sehari.",
        aliases=["stat", "statistik"]
    )
    async def cmd_tampil_stats(self, ctx:commands.Context):
        await self._pastikan_hari_aktif()
        sekarang = datetime.now(WIB)
        container = self._buat_container_laporan(ctx.guild, sekarang)
        await ctx.reply(view=discord.ui.LayoutView().add_item(container))
    
    @tasks.loop(minutes=5)
    async def tugas_simpan_periodik(self):
        """Nyimpan data statistik ke SQLite tiap 5 menit supaya gak kena DB Lock."""
        if self._tanggal_laporan_tertunda is not None:
            return
        await self._simpan_statistik_async()
    
    @tugas_simpan_periodik.before_loop
    async def sebelum_tugas_simpan_periodik(self):
        await self.bot.wait_until_ready()
    
    @tasks.loop(time=time(hour=0, minute=0, second=0, tzinfo=WIB))
    async def tugas_laporan_harian(self):
        hari_ini = datetime.now(WIB).strftime("%Y-%m-%d")
        target_tanggal = (
            self.tanggal_aktif
            if self.tanggal_aktif != hari_ini
            else (datetime.now(WIB) - timedelta(days=1)).strftime("%Y-%m-%d")
        )
        await self._proses_pergantian_hari(target_tanggal)
    
    @tugas_laporan_harian.before_loop
    async def sebelum_tugas_laporan_harian(self):
        await self.bot.wait_until_ready()
        self._sinkronkan_member_vc_aktif()
        
        if self._tanggal_laporan_tertunda is not None:
            await self._proses_pergantian_hari(self._tanggal_laporan_tertunda)
    
    @tugas_laporan_harian.error
    async def error_tugas_laporan_harian(self, error:BaseException):
        print(f"⚠️ [Daily Stats] Task laporan harian mengalami error: {error}. Me-restart task...", flush=True)
        await asyncio.sleep(5)
        if not self.tugas_laporan_harian.is_running():
            self.tugas_laporan_harian.restart()


async def setup(bot: commands.Bot):
    await bot.add_cog(StatistikHarian(bot))