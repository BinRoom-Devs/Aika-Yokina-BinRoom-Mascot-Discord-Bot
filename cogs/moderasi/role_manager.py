import discord
from discord.ext import commands

import config


class RoleManager(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
    
    @commands.hybrid_command(name="addrole", description="Nambahin role ke member (mendukung bulk).")
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def addrole(
        self,
        ctx: commands.Context,
        members: commands.Greedy[discord.Member],
        roles: commands.Greedy[discord.Role],
        *,
        reason: str | None = "*Tanpa alasan.*"
    ):
        if not members or not roles:
            prefix = '/' if ctx.interaction is not None else 'ak!'
            pesan = (
                "Tentukan member dan role yang ingin ditambahkan.\n"
                f"> Contoh: `{prefix}addrole [@MEMBER] [@ROLE]`\n"
                f"> Bulk: `{prefix}addrole [@MEMBER1 @MEMBER2] [@ROLE1 @ROLE2]`\n"
                "-# (Jangan pakai kurung sikunya [])"
            )

            await ctx.reply(pesan, ephemeral=True)
            return
        
        # cek urutan di semua role
        invalid_roles = [r for r in roles if r >= ctx.author.top_role and ctx.author != ctx.guild.owner]
        if invalid_roles:
            await ctx.reply(f"💢 Role ini setara/lebih tinggi dari role kamu: {', '.join(r.mention for r in invalid_roles)}", ephemeral=True)
            return
        
        invalid_roles = [r for r in roles if r >= ctx.guild.me.top_role]
        if invalid_roles:
            await ctx.reply(f"💢 Role ini lebih tinggi dari role bot: {', '.join(r.mention for r in invalid_roles)}", ephemeral=True)
            return
        
        total_success = 0
        total_failed = 0
        member_results = {}
        
        for member in members:
            member_success = []
            member_failed = []
            
            for role in roles:
                if role in member.roles:
                    member_failed.append(f"{role.mention} (udah punya)")
                    continue
                
                try:
                    await member.add_roles(role, reason=reason)
                    member_success.append(role.mention)
                except discord.Forbidden:
                    member_failed.append(f"{role.mention} (hierarki/izin)")
                except Exception as e:
                    member_failed.append(f"{role.mention} ({str(e)})")
            
            member_results[member.mention] = {
                "success": member_success,
                "failed": member_failed
            }
            total_success += len(member_success)
            total_failed += len(member_failed)
        
        alasan = '' if reason == "*Tanpa alasan.*" or reason is None else f"\nAlasan: {reason}"
        
        # Tentukan header dan warna berdasarkan hasil
        if total_success == 0:
            # Semua gagal
            header = "### ❌ Gagal memberikan role"
            accent_color = config.pengaturan.warna_merah
        elif total_failed == 0:
            # Semua berhasil
            header = "### ✅ Role diberikan"
            accent_color = roles[0].color if len(members) == 1 and len(roles) == 1 else config.pengaturan.warna_hijau
        else:
            # Sebagian berhasil, sebagian gagal
            header = "### ⚠️ Role sebagian diberikan"
            accent_color = config.pengaturan.warna_kuning
        
        container = discord.ui.Container(accent_color=accent_color)
        container.add_item(discord.ui.TextDisplay(content=header))
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        
        # susun container sesuai jenis operasi di atas
        if len(members) == 1 and len(roles) == 1:
            # satu member, satu role - footer di bawah
            if total_success == 0:
                # Error di atas, info di footer
                container.add_item(discord.ui.TextDisplay(
                    content=member_results[members[0].mention]['failed'][0]
                ))
                container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
                container.add_item(discord.ui.TextDisplay(
                    content=f"Member: {members[0].mention}  •  Role: {roles[0].mention}"
                ))
            else:
                # Footer info di bawah
                container.add_item(discord.ui.TextDisplay(
                    content=f"Member: {members[0].mention}  •  Role: {roles[0].mention}{alasan}"
                ))
        else:
            # bulk - detail member di tengah, summary di footer
            for member_mention, result in list(member_results.items())[:3]:
                container.add_item(discord.ui.TextDisplay(
                    content=f"**{member_mention}**: ✅{len(result['success'])} ❌{len(result['failed'])}"
                ))
                    
            if len(member_results) > 3:
                container.add_item(discord.ui.TextDisplay(content=f"...dan {len(member_results) - 3} member lainnya"))
                    
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(
                content=f"-# Member: {len(members)} orang  •  Role: {len(roles)} role  •  Berhasil: {total_success}  •  Gagal: {total_failed}{alasan}"
            ))
        
        await ctx.reply(
            view=discord.ui.LayoutView().add_item(container),
            allowed_mentions=discord.AllowedMentions.none()
        )
    
    @commands.hybrid_command(name="removerole", description="Ngilangin role dari member (mendukung bulk).")
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def removerole(
        self,
        ctx: commands.Context,
        members: commands.Greedy[discord.Member],
        roles: commands.Greedy[discord.Role],
        *,
        reason: str | None = "*Tanpa alasan.*"
    ):
        if not members or not roles:
            prefix = '/' if ctx.interaction is not None else 'ak!'
            pesan = (
                "Tentukan member dan role yang ingin dihapus.\n"
                f"> Contoh: `{prefix}removerole [@MEMBER] [@ROLE]`\n"
                f"> Bulk: `{prefix}removerole [@MEMBER1 @MEMBER2] [@ROLE1 @ROLE2]`\n"
                "-# (Jangan pakai kurung sikunya [])"
            )

            await ctx.reply(pesan, ephemeral=True)
            return
        
        # cek hierarki untuk semua role
        invalid_roles = [r for r in roles if r >= ctx.author.top_role and ctx.author != ctx.guild.owner]
        if invalid_roles:
            await ctx.reply(f"💢 Role ini setara/lebih tinggi dari role kamu: {', '.join(r.mention for r in invalid_roles)}", ephemeral=True)
            return
        
        invalid_roles = [r for r in roles if r >= ctx.guild.me.top_role]
        if invalid_roles:
            await ctx.reply(f"💢 Role ini lebih tinggi dari role bot: {', '.join(r.mention for r in invalid_roles)}", ephemeral=True)
            return
        
        total_success = 0
        total_failed = 0
        member_results = {}
        
        for member in members:
            member_success = []
            member_failed = []
            
            for role in roles:
                if role not in member.roles:
                    member_failed.append(f"{role.mention} (gak punya)")
                    continue
                
                try:
                    await member.remove_roles(role, reason=reason)
                    member_success.append(role.mention)
                except discord.Forbidden:
                    member_failed.append(f"{role.mention} (hierarki/izin)")
                except Exception as e:
                    member_failed.append(f"{role.mention} ({str(e)})")
            
            member_results[member.mention] = {
                "success": member_success,
                "failed": member_failed
            }
            total_success += len(member_success)
            total_failed += len(member_failed)
        
        alasan = '' if reason == "*Tanpa alasan.*" or reason is None else f"\nAlasan: {reason}"
        
        # Tentukan header dan warna berdasarkan hasil
        if total_success == 0:
            # Semua gagal
            header = "### ❌ Gagal menghapus role"
            accent_color = config.pengaturan.warna_merah
        elif total_failed == 0:
            # Semua berhasil
            header = "### 🗑️ Role dicabut"
            accent_color = roles[0].color if len(members) == 1 and len(roles) == 1 else config.pengaturan.warna_kuning
        else:
            # Sebagian berhasil, sebagian gagal
            header = "### ⚠️ Role sebagian dihapus"
            accent_color = config.pengaturan.warna_kuning
        
        container = discord.ui.Container(accent_color=accent_color)
        container.add_item(discord.ui.TextDisplay(content=header))
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        
        # bikin container sesuai jenis operasi tadi
        if len(members) == 1 and len(roles) == 1:
            # single - footer di bawah
            if total_success == 0:
                # Error di atas, info di footer
                container.add_item(discord.ui.TextDisplay(
                    content=member_results[members[0].mention]['failed'][0]
                ))
                container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
                container.add_item(discord.ui.TextDisplay(
                    content=f"Member: {members[0].mention}  •  Role: {roles[0].mention}"
                ))
            else:
                # Footer info di bawah
                container.add_item(discord.ui.TextDisplay(
                    content=f"Member: {members[0].mention}  •  Role: {roles[0].mention}{alasan}"
                ))
        else:
            # bulk - detail member di tengah, summary di footer
            for member_mention, result in list(member_results.items())[:3]:
                container.add_item(discord.ui.TextDisplay(
                    content=f"**{member_mention}**: ✅{len(result['success'])} ❌{len(result['failed'])}"
                ))
            
            if len(member_results) > 3:
                container.add_item(discord.ui.TextDisplay(content=f"...dan {len(member_results) - 3} member lainnya"))
                    
            # Footer summary di bawah
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(
                content=f"-# Member: {len(members)} orang  •  Role: {len(roles)} role  •  Berhasil: {total_success}  •  Gagal: {total_failed}{alasan}"
            ))
        
        await ctx.reply(
            view=discord.ui.LayoutView().add_item(container),
            allowed_mentions=discord.AllowedMentions.none()
        )
    
    @addrole.error
    async def addrole_error(self, ctx: commands.Context, error: commands.CommandError):
        prefix = '/' if ctx.interaction is not None else 'ak!'

        if isinstance(error, commands.MissingPermissions):
            await ctx.reply("Kamu tidak punya izin `Manage Roles` untuk menggunakan command ini.", ephemeral=True)
        elif isinstance(error, commands.BotMissingPermissions):
            await ctx.reply("Bot tidak punya izin `Manage Roles` untuk melakukan aksi ini.", ephemeral=True)
        elif isinstance(error, commands.MissingRequiredArgument):
            pesan = (
                "Tentukan member dan role yang ingin ditambahkan.\n"
                f"> Contoh: `{prefix}addrole [@MEMBER] [@ROLE]`\n"
                f"> Bulk: `{prefix}addrole [@MEMBER1 @MEMBER2] [@ROLE1 @ROLE2]`\n"
                "-# (Jangan pakai kurung sikunya [])"
            )
            await ctx.reply(pesan, ephemeral=True)
    
    @removerole.error
    async def removerole_error(self, ctx: commands.Context, error: commands.CommandError):
        prefix = '/' if ctx.interaction is not None else 'ak!'
        if isinstance(error, commands.MissingPermissions):
            await ctx.reply("Kamu tidak punya izin `Manage Roles` untuk menggunakan command ini.", ephemeral=True)
        elif isinstance(error, commands.BotMissingPermissions):
            await ctx.reply("Bot tidak punya izin `Manage Roles` untuk melakukan aksi ini.", ephemeral=True)
        elif isinstance(error, commands.MissingRequiredArgument):
            pesan = (
                "Tentukan member dan role yang ingin dihapus.\n"
                f"> Contoh: `{prefix}removerole [@MEMBER] [@ROLE]`\n"
                f"> Bulk: `{prefix}removerole [@MEMBER1 @MEMBER2] [@ROLE1 @ROLE2]`\n"
                "-# (Jangan pakai kurung sikunya [])"
            )
            await ctx.reply(pesan, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(RoleManager(bot))