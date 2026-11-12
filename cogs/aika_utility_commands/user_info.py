import asyncio
import io

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

import config


class UserInfo(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
    
    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        return self._session
    
    async def cog_unload(self):
        if self._session and not self._session.closed:
            await self._session.close()
    
    async def baca_application_emojis(self) -> dict[str, str]:
        fallback = {
            "online": "🟢", "idle": "🌙", "dnd": "⛔", "offline": "⚪",
            "streaming": "🟣", "mobile": "📱", "hypesquad_bravery": "🛡️",
            "hypesquad_brilliance": "💎", "hypesquad_balance": "⚖️",
            "server_muted": "🔇", "server_deafen": "🔇", "self_deafen": "🔇",
            "screen_sharing": "🖥️", "unmuted_speaking": "🎤", "open_cam": "📹",
            "self_muted": "🎤",
        }
        try:
            emojis = await self.bot.fetch_application_emojis()
            get_e = lambda name: discord.utils.get(emojis, name=name)
            return {
                k: str(get_e(v)) if get_e(v) else fallback[k]
                for k, v in {
                    "online": "available_online", "idle": "idle", "dnd": "do_not_disturb",
                    "offline": "offline_or_invisible", "streaming": "streaming", "mobile": "online_mobile",
                    "hypesquad_bravery": "hypesquad_bravery", "hypesquad_brilliance": "hypesquad_brilliance",
                    "hypesquad_balance": "hypesquad_balance", "server_muted": "server_muted",
                    "server_deafen": "server_deafen", "self_deafen": "self_deafen",
                    "screen_sharing": "screen_sharing", "unmuted_speaking": "unmuted_speaking",
                    "open_cam": "open_cam", "self_muted": "self_muted",
                }.items()
            }
        except Exception:  # noqa: BLE001
            return fallback
    
    @staticmethod
    def _gabung_avatar_frame_blocking(avatar_bytes: bytes, frame_bytes: bytes | None) -> tuple[bytes, str]:
        from PIL import Image, ImageDraw
        
        canvas_size = 256
        avatar_size = int(canvas_size * 0.78)
        offset = (canvas_size - avatar_size) // 2
        
        mask = Image.new("L", (avatar_size, avatar_size), 0)
        draw = ImageDraw.Draw(mask)
        draw.ellipse((0, 0, avatar_size, avatar_size), fill=255)
        
        try:
            with Image.open(io.BytesIO(avatar_bytes)) as avatar_img:
                avatar_animated = getattr(avatar_img, "is_animated", False)
                avatar_n_frames = getattr(avatar_img, "n_frames", 1) if avatar_animated else 1
                avatar_duration = avatar_img.info.get('duration', 40)
                
                frame_animated = False
                frame_n_frames = 1
                frame_duration = 40
                frame_img = None
                
                if frame_bytes:
                    try:
                        frame_img = Image.open(io.BytesIO(frame_bytes))
                        frame_animated = getattr(frame_img, "is_animated", False)
                        frame_n_frames = getattr(frame_img, "n_frames", 1) if frame_animated else 1
                        frame_duration = frame_img.info.get('duration', 40)
                    except Exception:  # noqa: BLE001
                        frame_img = None
                
                if not avatar_animated and not frame_animated:
                    avatar = avatar_img.convert("RGBA").resize((avatar_size, avatar_size), Image.Resampling.LANCZOS)
                    base = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
                    base.paste(avatar, (offset, offset), mask)
                    
                    if frame_img:
                        with frame_img.convert("RGBA") as f_img:
                            f_img = f_img.resize((canvas_size, canvas_size), Image.Resampling.LANCZOS)
                            base.paste(f_img, (0, 0), f_img)
                        frame_img.close()
                    
                    output = io.BytesIO()
                    base.save(output, format="PNG")
                    output.seek(0)
                    return output.read(), "avatar_frame.png"
                
                total_frames = max(avatar_n_frames, frame_n_frames)
                duration = max(avatar_duration, frame_duration)
                frames_output = []
                
                for i in range(total_frames):
                    base = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
                    
                    if avatar_animated:
                        avatar_img.seek(i % avatar_n_frames)
                    curr_avatar = avatar_img.convert("RGBA").resize((avatar_size, avatar_size), Image.Resampling.BILINEAR)
                    
                    avatar_masked = Image.new("RGBA", (avatar_size, avatar_size), (0, 0, 0, 0))
                    avatar_masked.paste(curr_avatar, (0, 0), mask)
                    
                    base.paste(avatar_masked, (offset, offset), avatar_masked)
                    
                    if frame_img:
                        if frame_animated:
                            frame_img.seek(i % frame_n_frames)
                        curr_frame = frame_img.convert("RGBA").resize((canvas_size, canvas_size), Image.Resampling.BILINEAR)
                        base.paste(curr_frame, (0, 0), curr_frame)
                    
                    p_frame = base.convert("P", palette=Image.Palette.ADAPTIVE, colors=255)
                    mask_transparan = base.split()[3].point(lambda p: 255 if p < 128 else 0)
                    p_frame.paste(255, mask_transparan)
                    
                    frames_output.append(p_frame)
                
                if frame_img:
                    frame_img.close()
                
                output = io.BytesIO()
                if frames_output:
                    frames_output[0].save(
                        output,
                        format="GIF",
                        save_all=True,
                        append_images=frames_output[1:],
                        duration=duration,
                        loop=0,
                        transparency=255,
                        disposal=2
                    )
                output.seek(0)
                return output.read(), "avatar_frame.gif"
        except Exception:  # noqa: BLE001
            return avatar_bytes, "avatar.png"
    
    async def _unduh_bytes(self, url: str) -> bytes | None:
        try:
            async with self.session.get(url) as resp:
                if resp.status == 200:
                    return await resp.read()
        except Exception:  # noqa: BLE001, S110
            pass
        return None
    
    @commands.hybrid_command(
        name="userinfo",
        description="Nampilin informasi lengkap tentang akun seseorang.",
        aliases=["uinfo", "user", "pengguna", "whois"]
    )
    @app_commands.describe(target_user="Pengguna yang ingin diperiksa (Default: diri sendiri)")
    async def user_info(
        self,
        ctx: commands.Context,
        target_user: discord.Member | discord.User | None = None
    ):
        await ctx.defer()
        
        target = target_user or ctx.author
        if ctx.guild and isinstance(target, discord.User):
            target = ctx.guild.get_member(target.id) or target
        
        # Ambil objek User penuh untuk mendapatkan avatar_decoration / accent_color jika belum ada di cache Member
        full_user = target
        if not hasattr(target, "avatar_decoration") or target.avatar_decoration is None or getattr(target, "accent_color", None) is None:
            try:
                full_user = await self.bot.fetch_user(target.id)
            except discord.HTTPException:
                pass
        
        is_member = isinstance(target, discord.Member)
        app_emojis = await self.baca_application_emojis()
        
        status_str = "offline/invisible"
        status_emoji = app_emojis["offline"]
        
        if is_member:
            status_map = {
                discord.Status.online: app_emojis["online"],
                discord.Status.idle: app_emojis["idle"],
                discord.Status.dnd: app_emojis["dnd"],
                discord.Status.offline: app_emojis["offline"],
            }
            status_emoji = status_map.get(target.status, app_emojis["offline"])
            status_str = str(target.status)
            
            if any(isinstance(act, discord.Streaming) for act in target.activities):
                status_emoji = app_emojis["streaming"]
                status_str = "streaming"
            elif target.mobile_status != discord.Status.offline and target.desktop_status == discord.Status.offline:
                status_emoji = app_emojis["mobile"]
                status_str = "online di perangkat mobile"
            elif target.status == discord.Status.dnd:
                status_str = "dalam mode jangan ganggu (DND)"
            elif target.status == discord.Status.idle:
                status_str = "idling"
        
        accent = getattr(full_user, 'accent_color', None)
        accent_val = accent.value if accent else config.pengaturan.warna_aika
        if is_member and target.top_role and target.top_role.color.value != 0:
            accent_val = target.top_role.color.value
        
        # 1. Header
        header_1 = f"### {'👤' if not target.bot else '🤖'}  Informasi {'Pengguna' if not target.bot else 'Bot'} — {target.mention}"
        
        # 2. Bidang 1 (Profil Utama & Thumbnail)
        nama_tampil = target.global_name or target.display_name
        created_ts = int(target.created_at.timestamp())
        bidang_1 = (
            f"## {nama_tampil}\n"
            f"{target.name}\n"
            f"-# `{target.id}`  •  est. <t:{created_ts}:D>"
        )
        
        avatar_url = target.display_avatar.with_size(4096).url
        decoration = getattr(target, "avatar_decoration", None) or getattr(full_user, "avatar_decoration", None)
        decoration_url = decoration.with_size(4096).url if decoration else None
        
        # 3. Status Kustom & Aktivitas, Bidang 2 (Info Server), dan Role
        status_kustom_text = None
        bidang_2_text = None
        role_text = None
        
        if is_member:
            # Cek Custom Status / Aktivitas
            act_lines = []
            for act in target.activities:
                if isinstance(act, discord.CustomActivity):
                    emoji = f"{act.emoji} " if act.emoji else ""
                    teks = act.name if (act.name and act.name != "Custom Status") else ""
                    if emoji or teks:
                        act_lines.append(f"> {emoji}{teks}".strip())
                elif act.type == discord.ActivityType.playing or isinstance(act, discord.Game):
                    details = f" *({act.details})*" if getattr(act, 'details', None) else ""
                    act_lines.append(f"- Bermain/membuka: **{act.name}**{details}")
                elif isinstance(act, discord.Streaming):
                    act_lines.append(f"- Streaming: [{act.name}]({act.url})")
                elif isinstance(act, discord.Spotify):
                    act_lines.append(f"- Mendengarkan Spotify: {act.title} — *{act.artist}*")
                elif act.type == discord.ActivityType.listening:
                    act_lines.append(f"- Mendengarkan: {act.name}")
                elif act.type == discord.ActivityType.watching:
                    act_lines.append(f"- Menonton: {act.name}")
            
            if act_lines:
                status_kustom_text = "\n".join(act_lines)
            
            # Info bergabung ke server
            if target.joined_at:
                joined_ts = int(target.joined_at.timestamp())
                joined_str = f"<t:{joined_ts}:R> (<t:{joined_ts}:D>)"
            else:
                joined_str = "tidak diketahui"
                
            join_position = "tidak diketahui"
            if ctx.guild and target.joined_at:
                sorted_members = sorted([m for m in ctx.guild.members if m.joined_at], key=lambda m: m.joined_at)
                try:
                    pos = sorted_members.index(target) + 1
                    join_position = f"ke-{pos}"
                except ValueError:
                    pass
            
            bidang_2_lines = [
                f"- Bergabung ke server: {joined_str}",
                f"- Member keberapa bergabung: {join_position}",
            ]
            
            if target.premium_since:
                boosted_ts = int(target.premium_since.timestamp())
                bidang_2_lines.append(f"- Mulai Boost Server: <t:{boosted_ts}:R>")
            
            if target.voice and target.voice.channel:
                vc_info = f"{target.voice.channel.mention}"
                if target.voice.self_mute or target.voice.mute: vc_info += " (Muted)"
                if target.voice.self_deaf or target.voice.deaf: vc_info += " (Deafened)"
                if target.voice.self_stream: vc_info += " (Live/Screen Share)"
                bidang_2_lines.append(f"- Sedang VC di: {vc_info}")
                
            bidang_2_text = "\n".join(bidang_2_lines)
            
            # Role
            roles = [r.mention for r in reversed(target.roles) if not r.is_default()]
            total_roles = len(roles)
            if total_roles > 0:
                daftar_role = ", ".join(roles[:8])
                if total_roles > 8:
                    daftar_role += f" *(dan {total_roles - 8} role lainnya)*"
                role_text = f"Role ({total_roles}):\n> {daftar_role}"
            else:
                role_text = "Role (0):\n> Tidak memiliki role khusus."
        
        footer_base = f"-# {status_emoji}  {target.name} saat ini sedang {status_str}."
        
        def bangun_container(thumb_url: str, teks_footer: str) -> discord.ui.Container:
            c = discord.ui.Container(accent_color=accent_val)
            c.add_item(discord.ui.TextDisplay(content=header_1))
            c.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            
            c.add_item(discord.ui.Section(
                discord.ui.TextDisplay(content=bidang_1),
                accessory=discord.ui.Thumbnail(media=thumb_url)
            ))
            c.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            
            if status_kustom_text:
                c.add_item(discord.ui.TextDisplay(content=status_kustom_text))
                c.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            
            if is_member:
                c.add_item(discord.ui.TextDisplay(content=bidang_2_text))
                c.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
                
                c.add_item(discord.ui.TextDisplay(content=role_text))
                c.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            
            c.add_item(discord.ui.TextDisplay(content=teks_footer))
            return c
        
        # Kirim tampilan awal sambil menggabungkan gambar avatar & frame
        container_sementara = bangun_container(
            avatar_url,
            f"{footer_base}  •  Memuat ikon avatar beserta animasi frame..."
        )
        view_sementara = discord.ui.LayoutView().add_item(container_sementara)
        pesan_terkirim = await ctx.reply(view=view_sementara, allowed_mentions=discord.AllowedMentions.none())
        
        avatar_bytes, frame_bytes = await asyncio.gather(
            self._unduh_bytes(avatar_url),
            self._unduh_bytes(decoration_url) if decoration_url else asyncio.sleep(0, result=None)
        )
        
        if avatar_bytes:
            img_bytes, filename = await asyncio.to_thread(
                self._gabung_avatar_frame_blocking, avatar_bytes, frame_bytes
            )
            file_lampiran = discord.File(io.BytesIO(img_bytes), filename=filename)
            
            container_final = bangun_container(f"attachment://{filename}", footer_base)
            view_final = discord.ui.LayoutView().add_item(container_final)
            
            try:
                await pesan_terkirim.edit(
                    view=view_final,
                    attachments=[file_lampiran],
                    allowed_mentions=discord.AllowedMentions.none()
                )
            except discord.HTTPException:
                pass


async def setup(bot: commands.Bot):
    await bot.add_cog(UserInfo(bot))