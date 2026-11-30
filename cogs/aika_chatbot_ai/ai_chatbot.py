"""Berisi otak utama AI chatbot Aika."""

import asyncio
import random
import re
import time
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands
from groq import APIError, BadRequestError, Groq, RateLimitError

import config
import database

from ._config import (
    GROQ_API_KEY,
    ID_ROLE_REASONING,
    MAKS_GAMBAR_PER_CHAT,
    MAKS_KONTEKS_CHANNEL,
    MAKS_TOKEN_RESPON,
    PERKIRAAN_TOKEN_DEFAULT,
    RE_BARIS_BARU_GANDA,
    RE_HAPUS_TAG_KONTEN,
    RE_WAKTU_RATE_LIMIT,
    WAKTU_TUNGGU_MENTION,
    WAKTU_TUNGGU_SALURAN_TARGET,
    WARNA_AIKA,
)
from ._persona import infokan_instruksi_sistem, muat_lore_cerita
from ._rate_limiter import PembatasRate
from ._utils import (
    ekstrak_teksnya_doang,
    emoji_saja,
    hapus_alur_berpikir,
    ilangin_mention,
    masukin_ke_component_v2,
    proses_gambar,
    sanitasi_matematika,
)
from ._views import buat_ulang_konteks_standalone


class LocalRateLimitError(Exception):
    """Exception untuk rate limit lokal."""
    pass


class BantuanChatAI:
    """Kelas helper untuk fungsi-fungsi pendukung chatbot AI."""
    
    def __init__(self, bot, config_groq):
        self.bot = bot
        self.config_groq = config_groq
        self.user_cooldowns = {}
    
    async def cek_cooldown(self, user_id:int, dalam_target_channel:bool, message:discord.Message) -> bool:
        """Cek apakah user masih dalam cooldown. Return True jika boleh lanjut, False jika masih cooldown."""

        waktu_cooldown = WAKTU_TUNGGU_SALURAN_TARGET if dalam_target_channel else WAKTU_TUNGGU_MENTION
        sekarang = time.time()
        waktu_berlalu = sekarang - self.user_cooldowns.get(user_id, 0)
        
        if waktu_berlalu < waktu_cooldown:
            sisa_detik = waktu_cooldown - waktu_berlalu
            target_time = int(time.time() + sisa_detik)
            balasan = (
                "Sabar napa, ngirimnya jgn cepet-cepet! 🤌"
                if dalam_target_channel 
                else f"Sabar, di luar channel khusus tunggu <t:{target_time}:R> lagi kalau mau nge-tag Aika! 😤"
            )
            delete_after = 4 if dalam_target_channel else None
            await message.reply(balasan, delete_after=delete_after, allowed_mentions=discord.AllowedMentions.none())
            return False
        
        self.user_cooldowns[user_id] = sekarang
        return True
    
    def cek_admin(self, member:discord.Member) -> bool:
        """Cek apakah member adalah admin atau owner guild."""
        return (
            member.guild_permissions.administrator or 
            member.id == member.guild.owner_id
        )
    
    def proses_lampiran_gambar(self, attachments:list[discord.Attachment]) -> tuple[list,str]:
        """Proses lampiran gambar dari pesan. Return (contents, error_message)."""

        contents = []
        jumlah_gambar = 0
        
        if len(attachments) > MAKS_GAMBAR_PER_CHAT:
            return [], f"Aika cuma bisa proses sampai {MAKS_GAMBAR_PER_CHAT} gambar doang.. 😔"
        
        for attachment in attachments:
            if attachment.content_type and attachment.content_type.startswith("image/"):
                if jumlah_gambar >= MAKS_GAMBAR_PER_CHAT:
                    break
                data_gambar = proses_gambar(attachment)
                if data_gambar is None:
                    return [], "Gambarnya kegedean, ih... 😭 Melebihi 20 MB...\nCoba kompres plis..."
                contents.append(data_gambar)
                jumlah_gambar += 1
        
        return contents, ""
    
    def cek_pesan_valid(self, message:discord.Message) -> tuple[bool,bool,bool]:
        """Cek validitas pesan dan return (should_process, dalam_target_channel, is_mentioned)."""

        if message.author.bot or message.guild is None or message.content.startswith("ak!"):
            return False, False, False
        
        dalam_target_channel = (message.channel.id == self.config_groq.target_channel_id)
        is_mentioned = self.bot.user.mentioned_in(message)
        
        if not dalam_target_channel and not is_mentioned:
            return False, False, False
        
        return True, dalam_target_channel, is_mentioned
    
    def deteksi_mode_penalaran(self, message:discord.Message) -> bool:
        """Deteksi apakah pesan memicu mode penalaran."""
        str_role_id = str(ID_ROLE_REASONING)
        return (
            any(role.id == ID_ROLE_REASONING for role in message.role_mentions)
            or f"<@&{str_role_id}>" in message.content
            or "@reasoning" in message.content.lower()
        )
    
    def siapkan_konten_pesan(self, message:discord.Message, is_mentioned:bool, gambar_contents:list) -> tuple[list,bool,bool]:
        """Siapkan konten pesan untuk AI. Return (contents, mode_emoji_saja, penalaran_nyala)."""

        str_role_id = str(ID_ROLE_REASONING)
        penalaran_nyala = self.deteksi_mode_penalaran(message)
        
        teks_bersih = message.clean_content
        if is_mentioned:
            teks_bersih = (
                message.content
                .replace(f"<@{self.bot.user.id}>", "")
                .replace(f"<@!{self.bot.user.id}>", "")
                .replace(f"<@&{str_role_id}>", "")
            )
        teks_bersih = re.sub(r'@reasoning\b', '', teks_bersih, flags=re.IGNORECASE).strip()

        mode_emoji_saja = emoji_saja(teks_bersih)
        if mode_emoji_saja:
            penalaran_nyala = False
        
        contents = list(gambar_contents)
        if teks_bersih:
            contents.insert(0, {"type": "text", "text": teks_bersih})
        
        return contents, mode_emoji_saja, penalaran_nyala
    
    async def kirim_respon_ai(self, message:discord.Message, teks_keluaran:str, penalaran_nyala:bool, chat_id:int|None):
        """Kirim respon AI ke channel dengan format yang sesuai."""

        if penalaran_nyala:
            teks_keluaran_clean = hapus_alur_berpikir(teks_keluaran)
            teks_sebelum, v2_components, teks_sesudah = masukin_ke_component_v2(teks_keluaran_clean)
            
            urutan_pesan = []
            if teks_sebelum:
                urutan_pesan.append({"type":"text", "content":teks_sebelum})
            if v2_components:
                container = discord.ui.Container()
                for comp in v2_components:
                    container.add_item(comp)
                view = discord.ui.LayoutView()
                view.add_item(container)
                urutan_pesan.append({"type":"view", "view":view})
            if teks_sesudah:
                urutan_pesan.append({"type":"text", "content":teks_sesudah})
            if not urutan_pesan:
                urutan_pesan.append({"type":"text", "content":teks_keluaran_clean})
            
            sudah_dibalas = False
            for item in urutan_pesan:
                if not sudah_dibalas:
                    if item["type"] == "text":
                        await message.reply(content=item["content"], allowed_mentions=discord.AllowedMentions.none())
                    else:
                        await message.reply(view=item["view"], allowed_mentions=discord.AllowedMentions.none())
                    sudah_dibalas = True
                else:
                    if item["type"] == "text":
                        await message.channel.send(content=item["content"], allowed_mentions=discord.AllowedMentions.none())
                    else:
                        await message.channel.send(view=item["view"], allowed_mentions=discord.AllowedMentions.none())
        else:
            clean_output = RE_HAPUS_TAG_KONTEN.sub("", teks_keluaran).strip()
            clean_output = RE_BARIS_BARU_GANDA.sub("\n\n", clean_output)
            await message.reply(clean_output, allowed_mentions=discord.AllowedMentions.none())
        
        if message.guild:
            token_usage = self.config_groq.last_api_meta.get("total_tokens", 0)
            self.bot.dispatch(
                "ai_log",
                message.guild,
                message.author,
                "Respon Dikirim",
                f"[Respon]({message.jump_url}) berhasil dikirim untuk {message.author.mention}\n-# Token terpakai: `{token_usage}`",
                WARNA_AIKA,
                None,
                chat_id
            )
    
    async def handle_ai_error(self, message:discord.Message, e:Exception):
        """Handle error dari API AI."""

        if isinstance(e, LocalRateLimitError):
            clean_reason = str(e).replace("Local Safety Net:", "").strip()
            reply = f"Aika lagi rehat bentar, ya... 😩\n`({clean_reason})`"
            await message.reply(reply, allowed_mentions=discord.AllowedMentions.none())
            return
        
        elif isinstance(e, RateLimitError):
            if message.guild:
                self.bot.dispatch(
                    "ai_log",
                    message.guild,
                    message.author,
                    "Rate Limit Tercapai",
                    f"Pesan dari {message.author.mention} memicu Rate Limit AI.\n`{e!s}`",
                    discord.Color(config.pengaturan.warna_merah)
                )
            
            error_msg = str(e)
            
            kecocokan = RE_WAKTU_RATE_LIMIT.search(error_msg)
            if kecocokan:
                hours = float(kecocokan.group(1) or 0)
                minutes = float(kecocokan.group(2) or 0)
                seconds = float(kecocokan.group(3) or 0)
                total_seconds = int((hours * 3600) + (minutes * 60) + seconds)
                target_time = int(time.time() + total_seconds)
                reply = f"Duh, bentar... Aika rehat sejenak, ya. Coba lagi <t:{target_time}:R> (<t:{target_time}:t>) 😩"
            else:
                reply = "Duh, bentar... Aika rehat sejenak, ya. 😩"
            
            await message.reply(reply, allowed_mentions=discord.AllowedMentions.none())

        elif isinstance(e, BadRequestError):
            print(f"[Groq] Bad request: {e}")
            await message.reply("Hmm... Aika lagi belum bisa proses, ya, coba lagi nanti. 😵", allowed_mentions=discord.AllowedMentions.none())
        
        elif isinstance(e, APIError):
            print(f"[Groq] API error: {e}")
            if message.guild:
                self.bot.dispatch(
                    "ai_log",
                    message.guild,
                    message.author,
                    "API Error",
                    f"Gagal memproses pesan dari {message.author.mention}.\n`{e!s}`",
                    discord.Color(config.pengaturan.warna_merah)
                )
            await message.reply("Ntar, ya... server AI lagi error... 😩", allowed_mentions=discord.AllowedMentions.none())
        
        else:
            print(f"[Groq] Eror anomali: {type(e).__name__}: {e}")
            await message.reply("Aika lagi error bentar... 😵", allowed_mentions=discord.AllowedMentions.none())


class AIPersona(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        
        if not GROQ_API_KEY:
            raise RuntimeError("GROQ_API_KEY belum ditemukan di environment variable.")
        
        self.ai_client = Groq(api_key=GROQ_API_KEY)
        self.model = "qwen/qwen3.8-27b"
        
        self.target_channel_id = config.pengaturan.id_channel_aika or 0
        
        self.user_chats = {}
        self.max_memory_messages = 75
        self.channel_recent_messages = {}
        self.max_channel_context = MAKS_KONTEKS_CHANNEL
        
        self.limiter = PembatasRate()
        self.last_api_meta = {}
        self.session_usage = {
            "total_requests": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0
        }
        
        self.bantuan = BantuanChatAI(bot, self)
        self.base_instruction = ""
        self._system_prompt_cache = {}
        
        self.base_instruction = ""
        self._system_prompt_cache = {}
    
    async def cog_load(self):
        await self.buka_memori_chat()
        await muat_lore_cerita(self)
        self._invalidate_system_prompt_cache()
    
    def cog_unload(self):
        try:
            self.bot.tree.remove_command(buat_ulang_konteks_standalone.name, type=buat_ulang_konteks_standalone.type)
        except Exception:  # noqa: BLE001, S110
            pass
    
    async def buka_memori_chat(self):
        try:
            self.user_chats = await database.load_all_user_chats()
        except Exception as e:  # noqa: BLE001
            print(f"[SQLite] Debug memori eror: gagal memuat memori: {e}")
            self.user_chats = {}
    
    def _get_cached_system_prompt(self, adalah_admin:bool, konteks_waktu:str, emoji_saja:bool=False, penalaran_nyala:bool=False) -> dict:
        cache_key = (adalah_admin, konteks_waktu, emoji_saja, penalaran_nyala)
        
        if cache_key not in self._system_prompt_cache:
            self._system_prompt_cache[cache_key] = infokan_instruksi_sistem(
                self, adalah_admin, konteks_waktu, emoji_saja=emoji_saja, penalaran_nyala=penalaran_nyala
            )
        
        return self._system_prompt_cache[cache_key]
    
    def _invalidate_system_prompt_cache(self):
        self._system_prompt_cache.clear()
    
    async def simpan_chat(self, user_id:int|None=None) -> int | None:
        try:
            if user_id is not None:
                messages = self.user_chats.get(user_id, [])
                await database.save_user_chat(user_id, messages)
                return user_id
            else:
                for uid, chats in self.user_chats.items():
                    await database.save_user_chat(uid, chats)
                return None
        except Exception as e: # noqa: BLE001
            print(f"[SQLite] AI Chatbot: Gagal menyimpan memori: {e}")
            return None
    
    save_user_chats = simpan_chat
    
    def hitung_konteks_optimal(self, chat:list, konteks_channel:list|None=None) -> list:
        total_token_limit = 6000
        token_sistem = 400
        token_tersedia = total_token_limit - token_sistem
        
        def _hitung_token_pesan(msg: dict) -> int:
            konten = msg.get("content", "")
            return len(konten) // 4
        
        semua_pesan = []
        
        if konteks_channel:
            for msg in konteks_channel:
                semua_pesan.append(("channel", msg))
        
        for idx, msg in enumerate(chat):
            semua_pesan.append(("chat", msg, idx))
        
        semua_pesan.reverse()
        
        konteks_final = []
        token_terpakai = 0
        
        for item in semua_pesan:
            if item[0] == "channel":
                msg = item[1]
                token_pesan = _hitung_token_pesan(msg)
            else:
                msg = item[1]
                idx_asli = item[2]
                token_pesan = _hitung_token_pesan(msg)
            
            if token_terpakai + token_pesan > token_tersedia:
                break
            
            konteks_final.append(msg)
            token_terpakai += token_pesan
        
        konteks_final.reverse()
        
        batas_fallback = min(8 + len(chat) // 4, 20)
        if len(konteks_final) < 3:
            konteks_final = chat[-batas_fallback:]
        
        return konteks_final
    
    def perkirakan_token_dari_konten(self, contents:list) -> int:
        total_karakter = 0
        for item in contents:
            if item.get("type") == "text":
                total_karakter += len(item.get("text", ""))
            elif item.get("type") == "image_url":
                total_karakter += 500
        
        if total_karakter == 0:
            return PERKIRAAN_TOKEN_DEFAULT
        
        perkiraan_token = total_karakter // 4
        tambahan_sistem = 400
        total_terkira = perkiraan_token + tambahan_sistem
        
        return min(max(total_terkira, 500), 2000)
    
    def cari_atau_buat_chat(self, user_id:int) -> list:
        if user_id not in self.user_chats:
            self.user_chats[user_id] = []
        return self.user_chats[user_id]
    
    def rekam_pesan_channel(self, channel_id:int, user_id:int, role:str, content:str):
        if channel_id not in self.channel_recent_messages:
            self.channel_recent_messages[channel_id] = []
        
        self.channel_recent_messages[channel_id].append({
            "user_id": user_id,
            "role": role,
            "content": content
        })
        
        if len(self.channel_recent_messages[channel_id]) > self.max_channel_context:
            self.channel_recent_messages[channel_id] = self.channel_recent_messages[channel_id][-self.max_channel_context:]
    
    def dapatkan_konteks_channel(self, channel_id:int, current_user_id:int) -> list:
        if channel_id not in self.channel_recent_messages:
            return []
        
        context = []
        for msg in self.channel_recent_messages[channel_id]:
            role_display = "user" if msg["role"] == "user" else "assistant"
            context.append({
                "role": role_display,
                "content": f"[User {msg['user_id']}]: {msg['content']}" if msg["role"] == "user" else msg["content"]
            })
        
        return context
    
    async def buat_respon(
        self, 
        user_id: int, 
        adalah_admin: bool, 
        chat: list, 
        contents: list, 
        emoji_saja: bool = False,
        penalaran_nyala: bool = False, 
        channel_id:int | None=None
    ):
        perkiraan_token = self.perkirakan_token_dari_konten(contents)
        aman, alasan = self.limiter.cek_batas(perkiraan_token=perkiraan_token)
        if not aman:
            raise LocalRateLimitError(f"Local Safety Net: {alasan}")
        
        tz = timezone(timedelta(hours=7)) 
        sekarang = datetime.now(tz)
        
        hari_map = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
        bulan_map = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
        str_waktu = f"{hari_map[sekarang.weekday()]}, {sekarang.day} {bulan_map[sekarang.month-1]} {sekarang.year} - {sekarang.strftime('%H:%M')} WIB"
        konteks_waktu = f"[Waktu pesan ini dikirim: {str_waktu}]"
        
        prompt_sistem = self._get_cached_system_prompt(adalah_admin, konteks_waktu, emoji_saja=emoji_saja, penalaran_nyala=penalaran_nyala)
        
        konteks_channel = None
        if channel_id and channel_id == self.target_channel_id:
            konteks_channel = self.dapatkan_konteks_channel(channel_id, user_id)
        
        konteks_mentah = self.hitung_konteks_optimal(chat, konteks_channel)
        
        konteks_final = [
            {
                "role": m["role"],
                "content": (m["content"][:350].rsplit(" ", 1)[0] + "... [dipotong]")
                if m["role"] == "assistant" and len(m["content"]) > 350 else m["content"]
            }
            for m in konteks_mentah
        ]
        
        isi_pesan = [prompt_sistem] + konteks_final + [{"role": "user", "content": contents}]
        
        try:
            respon_mentah = await asyncio.to_thread(
                self.ai_client.chat.completions.with_raw_response.create,
                model=self.model,
                messages=isi_pesan,
                temperature=0.2,
                reasoning_effort="low" if penalaran_nyala else "none",
                reasoning_format="hidden",
                max_completion_tokens=4096 if penalaran_nyala else MAKS_TOKEN_RESPON,
            )
            
            respon = respon_mentah.parse()
            headers = respon_mentah.headers
            penggunaan = respon.usage
            
            self.limiter.rekam_penggunaan(penggunaan.total_tokens)
            
            self.last_api_meta = {
                "timestamp": time.time(),
                "model": respon.model,
                "prompt_tokens": penggunaan.prompt_tokens,
                "completion_tokens": penggunaan.completion_tokens,
                "total_tokens": penggunaan.total_tokens,
                "queue_time": getattr(penggunaan, "queue_time", 0.0),
                "prompt_time": getattr(penggunaan, "prompt_time", 0.0),
                "completion_time": getattr(penggunaan, "completion_time", 0.0),
                "total_time": getattr(penggunaan, "total_time", 0.0),
                "tok_per_sec": (penggunaan.completion_tokens / penggunaan.completion_time) if getattr(penggunaan, "completion_time", 0) > 0 else 0.0,
                "limit_req_daily": headers.get("x-ratelimit-limit-requests", "N/A"),
                "rem_req_daily": headers.get("x-ratelimit-remaining-requests", "N/A"),
                "reset_req_daily": headers.get("x-ratelimit-reset-requests", "N/A"),
                "limit_tok_min": headers.get("x-ratelimit-limit-tokens", "N/A"),
                "rem_tok_min": headers.get("x-ratelimit-remaining-tokens", "N/A"),
                "reset_tok_min": headers.get("x-ratelimit-reset-tokens", "N/A"),
            }
            
            self.session_usage["total_requests"] += 1
            self.session_usage["prompt_tokens"] += penggunaan.prompt_tokens
            self.session_usage["completion_tokens"] += penggunaan.completion_tokens
            self.session_usage["total_tokens"] += penggunaan.total_tokens
            
            teks_keluaran = respon.choices[0].message.content or "Hmm... Aika lagi blank. 😵"
            
            teks_murni_dari_user = ekstrak_teksnya_doang(contents)
            teks_riwayat_bot = hapus_alur_berpikir(RE_HAPUS_TAG_KONTEN.sub("", teks_keluaran).strip())
            
            if penalaran_nyala and len(teks_riwayat_bot) > 350:
                teks_riwayat_bot = teks_riwayat_bot[:350].rsplit(" ", 1)[0] + "... [penjelasan panjang dipotong di memori]"
            
            chat.append({"role": "user", "content": teks_murni_dari_user.strip()})
            chat.append({"role": "assistant", "content": teks_riwayat_bot})
            
            if channel_id and channel_id == self.target_channel_id:
                self.rekam_pesan_channel(channel_id, user_id, "user", teks_murni_dari_user.strip())
                self.rekam_pesan_channel(channel_id, user_id, "assistant", teks_riwayat_bot)
            
            if len(chat) > self.max_memory_messages:
                batas_potong = self.max_memory_messages - (self.max_memory_messages % 2)
                chat = chat[-batas_potong:]
                self.user_chats[user_id] = chat
            
            chat_id = await self.simpan_chat(user_id)
            return teks_keluaran, chat_id
            
        except Exception as e:
            print(f"[Groq] Gagal terhubung ke Groq: {e}")
            raise
    
    async def handle_pesan_stiker(self, message:discord.Message):
        stiker = message.stickers[0]
        
        dalam_target_channel = (message.channel.id == self.target_channel_id)
        is_mentioned = self.bot.user.mentioned_in(message)

        if not dalam_target_channel and not is_mentioned:
            return
        
        if not await self.bantuan.cek_cooldown(message.author.id, dalam_target_channel, message):
            return

        chat = self.cari_atau_buat_chat(message.author.id)
        
        # Extract more sticker information for better AI understanding
        info_stiker = f"[Sticker Discord]"
        info_stiker += f"\n- Nama: {stiker.name}"
        
        try:
            info_stiker += f"\n- Format: {stiker.format.name}"
        except Exception:  # noqa: BLE001
            info_stiker += f"\n- Format: Unknown"
        
        try:
            if stiker.description:
                info_stiker += f"\n- Deskripsi: {stiker.description}"
        except Exception:  # noqa: BLE001
            pass
        
        try:
            if hasattr(stiker, 'pack_id') and stiker.pack_id:
                info_stiker += f"\n- Dari pack ID: {stiker.pack_id}"
        except Exception:  # noqa: BLE001
            pass
        
        isi = [{"type":"text", "text":info_stiker}]

        async with message.channel.typing():
            try:
                teks_keluaran, _ = await self.buat_respon(
                    message.author.id,
                    False,
                    chat,
                    isi,
                    emoji_saja=True,
                    penalaran_nyala=False
                )
                await message.reply(teks_keluaran, allowed_mentions=discord.AllowedMentions.none())
            except Exception as e:
                print(f"[Aika] Stiker eror: {e}")
                
                emot_fallback = ["😄", "🤣", "😊", "😍", "🥰", "😆", "🥳"]
                await message.reply(random.choice(emot_fallback))

    async def eksekusi_regenerate(self, interaction:discord.Interaction, target_message:discord.Message):
        user_id = interaction.user.id
        
        if interaction.guild is None:
            return
        
        if target_message.author.id != self.bot.user.id:
            await interaction.response.send_message("Fitur ini cuma bisa dipakai untuk respon milik Aika! 💢", ephemeral=True)
            return
        
        if target_message.interaction_metadata is not None:
            await interaction.response.send_message("Pesan ini cuma respon dari command, bukan hasil chat kita! 😤", ephemeral=True)
            return
        
        pesan_original_dari_user = None
        if target_message.reference and target_message.reference.message_id:
            try:
                pesan_original_dari_user = await target_message.channel.fetch_message(target_message.reference.message_id)
                if pesan_original_dari_user.content.strip().startswith("ak!"):
                    await interaction.response.send_message("Pesan ini cuma respon dari command, bukan hasil chat kita! 😤", ephemeral=True)
                    return
                
                if pesan_original_dari_user.author.id != user_id:
                    await interaction.response.send_message("Kamu gabisa nge-regenerate respon Aika ke orang lain! 😤", ephemeral=True)
                    return
            except discord.NotFound:
                pesan_original_dari_user = None
        
        chat = self.user_chats.get(user_id, [])
        if not chat or len(chat) < 2 or chat[-1]["role"] != "assistant":
            await interaction.response.send_message("Gak ada respon Aika yang bisa di-regenerate.", ephemeral=True)
            return
        
        chat_aika_terakhir = chat[-1]["content"]
        if target_message.content.strip() != chat_aika_terakhir.strip():
            await interaction.response.send_message("Kamu cuma bisa regenerate respon Aika yang **paling baru**! 💢", ephemeral=True)
            return
        
        await interaction.response.defer(ephemeral=True)
        
        # Make a copy of the current chat context to avoid corrupting self.user_chats on failure
        chat_copy = list(chat)
        _chat_aika_terakhir_mem = chat_copy.pop()
        dict_entri_terakhir_dari_user = chat_copy.pop()
        entri_terakhir_dari_user = dict_entri_terakhir_dari_user["content"]
        
        contents = []
        if pesan_original_dari_user and pesan_original_dari_user.attachments:
            if len(pesan_original_dari_user.attachments) > MAKS_GAMBAR_PER_CHAT:
                await interaction.followup.send(
                    f"Pesan asli punya lebih dari {MAKS_GAMBAR_PER_CHAT} gambar, gak bisa di-regenerate! 😭",
                    ephemeral=True
                )
                return
            
            contents, error_msg = self.bantuan.proses_lampiran_gambar(pesan_original_dari_user.attachments)
            if error_msg:
                await interaction.followup.send(error_msg, ephemeral=True)
                return
        
        teks_bersih = entri_terakhir_dari_user.replace("[User uploaded an image]", "").strip()
        if teks_bersih:
            contents.insert(0, {"type": "text", "text": teks_bersih})
        elif not contents:
            contents.insert(0, {"type": "text", "text": "Jelaskan gambar ini lagi."})
        
        adalah_admin = isinstance(interaction.user, discord.Member) and self.bantuan.cek_admin(interaction.user)
        
        try:
            teks_keluaran, _ = await self.buat_respon(user_id, adalah_admin, chat_copy, contents)
            teks_keluaran = sanitasi_matematika(teks_keluaran)
            teks_keluaran = ilangin_mention(teks_keluaran)
            
            self.user_chats[user_id] = chat_copy
            
            await target_message.edit(content=teks_keluaran)
            await interaction.delete_original_response()
        except Exception as e:  # noqa: BLE001
            print(f"[Regenerate Error]: {e}")
            await interaction.followup.send("Aika gagal generate ulang respon, coba lagi nanti.", ephemeral=True)
    
    @commands.Cog.listener()
    async def on_message(self, message:discord.Message):
        if message.stickers:
            await self.handle_pesan_stiker(message)
            return
        
        should_process, dalam_target_channel, is_mentioned = self.bantuan.cek_pesan_valid(message)
        if not should_process:
            return
        
        ctx = await self.bot.get_context(message)
        if ctx.valid:
            await self.bot.process_commands(message)
            return
        
        if message.content.strip().startswith(",,"):
            return
        
        if not await self.bantuan.cek_cooldown(message.author.id, dalam_target_channel, message):
            return
        
        adalah_admin = isinstance(message.author, discord.Member) and self.bantuan.cek_admin(message.author)
        
        chat = self.cari_atau_buat_chat(message.author.id)
        gambar_contents, error_msg = self.bantuan.proses_lampiran_gambar(message.attachments)
        if error_msg:
            await message.reply(error_msg)
            return
        
        contents, mode_emoji_saja, penalaran_nyala = self.bantuan.siapkan_konten_pesan(message, is_mentioned, gambar_contents)
        
        if not contents:
            if message.guild:
                self.bot.dispatch(
                    "ai_log",
                    message.guild,
                    message.author,
                    "Masalah Intent",
                    "`contents` kosong, kemungkinan intent `Message Content` tidak aktif.",
                    discord.Color(config.pengaturan.warna_merah)
                )
            return
        
        async with message.channel.typing():
            try:
                teks_keluaran, chat_id = await self.buat_respon(
                    message.author.id,
                    adalah_admin,
                    chat,
                    contents,
                    emoji_saja=mode_emoji_saja,
                    penalaran_nyala=penalaran_nyala
                )
                teks_keluaran = sanitasi_matematika(teks_keluaran)
                
                await self.bantuan.kirim_respon_ai(message, teks_keluaran, penalaran_nyala, chat_id)
                
            except Exception as e:  # noqa: BLE001
                await self.bantuan.handle_ai_error(message, e)


async def setup(bot):
    await bot.add_cog(AIPersona(bot))
    try:
        bot.tree.add_command(buat_ulang_konteks_standalone)
    except app_commands.CommandAlreadyRegistered:
        pass