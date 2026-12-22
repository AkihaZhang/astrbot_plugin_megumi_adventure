import asyncio
import base64
import shutil
from contextlib import suppress
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools

from .core import cards, commands, diagnostics, maintenance, notice, portraits, render
from .core.gacha import Templates
from .core.jobs import MAX_TRIES, GroupJobs, daily_backup
from .core.migrate import migrate_config
from .core.service import MegumiService, Reply
from .core.storage import Storage

PLUGIN_NAME = "astrbot_plugin_megumi_adventure"
PLUGIN_DIR = Path(__file__).parent
TEMPLATES_PATH = PLUGIN_DIR / "resources" / "templates.json"
DOMAIN_TICK_MINUTES = 5  # 惠惠领域每几分钟结算一次建筑工产出


class MegumiAdventure(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.templates = Templates.load(TEMPLATES_PATH)
        data_dir = StarTools.get_data_dir(PLUGIN_NAME)
        self.data_dir = data_dir
        db_path = data_dir / "megumi.db"
        self._import_legacy_db(db_path)
        self.storage = Storage(db_path, tz=self._tz())
        self.svc = MegumiService(self.storage, self.templates, self._cfg, self._now)
        self._migrate_config()
        changed = self.svc.sync_tiers()
        if changed:
            logger.info(f"[惠惠] 已按 templates.json 更新 {changed} 只惠惠的稀有度")
        self._lock = asyncio.Lock()
        self.timings = diagnostics.Timings()
        self._simulation = asyncio.Lock()
        self.jobs = GroupJobs(self.svc, self._call, self._push, logger)
        self._report_task: asyncio.Task | None = None
        self.version = notice.read_version(PLUGIN_DIR / "metadata.yaml")
        self.changelog = notice.load_changelog(PLUGIN_DIR / "CHANGELOG.md")
        self._notice_tries: dict[str, int] = {}
        self._notice_done = False

    async def initialize(self):
        if self._report_task is None or self._report_task.done():
            self._report_task = asyncio.create_task(self._report_loop())

    async def terminate(self):
        if self._report_task:
            self._report_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._report_task
            self._report_task = None
        await self._call(self.storage.close)

    # ---------- 工具 ----------

    @staticmethod
    def _import_legacy_db(db_path: Path) -> None:
        """1.0 版插件名是 astrbot_plugin_huihui_adventure，第一次启动时把它的数据库复制过来。"""
        legacy = db_path.parent.parent / "astrbot_plugin_huihui_adventure" / "huihui.db"
        if not db_path.exists() and legacy.exists():
            shutil.copy2(legacy, db_path)
            logger.info(f"[惠惠] 已从旧版插件导入数据：{legacy}")

    def _migrate_config(self) -> None:
        with self.storage.transaction():
            changed = migrate_config(self.config, self.storage)
            if changed:
                self.config.save_config()
                logger.info(f"[惠惠] 配置已更新为新默认值：{'；'.join(changed)}")

    def _backup_once_a_day(self) -> None:
        keep = int(self._cfg("backup_keep_days", 7))
        target = daily_backup(self.storage, self.data_dir / "backups", self._now().date(), keep)
        if target:
            logger.info(f"[惠惠] 已备份数据库：{target.name}")

    def _cfg(self, key: str, default):
        value = self.config.get(key, default)
        return default if value is None else value

    def _tz(self):
        name = str(self._cfg("timezone", "Asia/Shanghai") or "Asia/Shanghai")
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(name)
        except Exception:
            return timezone(timedelta(hours=8))  # 容器里缺时区数据时退回北京时间

    def _now(self) -> datetime:
        return datetime.now(self._tz())

    def _whitelist(self) -> list[str]:
        return [str(g).strip() for g in self._cfg("group_whitelist", []) if str(g).strip()]

    def _gid(self, event: AstrMessageEvent) -> str | None:
        """返回已启用的群号；私聊或不在白名单时返回 None。"""
        gid = str(event.get_group_id() or "")
        if gid and gid in self._whitelist():
            return gid
        return None

    def _is_manager(self, event: AstrMessageEvent) -> bool:
        if event.is_admin():
            return True
        if not self._cfg("allow_group_admin", True):
            return False
        raw = getattr(event.message_obj, "raw_message", None)
        sender = raw.get("sender") if isinstance(raw, dict) else getattr(raw, "sender", None)
        role = sender.get("role") if isinstance(sender, dict) else None
        return role in ("owner", "admin")

    @staticmethod
    def _text(event: AstrMessageEvent) -> str:
        return commands.MENTION.sub(" ", event.get_message_str()).strip()

    @staticmethod
    def _targets(event: AstrMessageEvent) -> list[str]:
        out = []
        for c in event.get_messages():
            if isinstance(c, Comp.At):
                qq = str(c.qq)
                if qq not in ("all", str(event.get_self_id())) and qq not in out:
                    out.append(qq)
        return out

    @staticmethod
    def _who(event: AstrMessageEvent) -> tuple[str, str]:
        uid = str(event.get_sender_id())
        return uid, (event.get_sender_name() or uid)

    async def _call(self, fn, *args, **kwargs):
        with self.timings.measure("业务"):
            async with self._lock:
                return await asyncio.to_thread(fn, *args, **kwargs)

    async def _action(self, event: AstrMessageEvent, fn, *args):
        """只按平台消息号去重。消息号缺失时，同一人可以连续发送相同文字。"""
        raw = getattr(getattr(event, "message_obj", None), "message_id", None)
        mid = str(raw or "").strip()
        key = None
        if mid.lower() not in ("", "0", "none", "null"):
            key = (str(event.unified_msg_origin), str(event.get_self_id()), str(event.get_sender_id()), mid)
        return await self._call(fn, *args, message_key=key)

    async def _render(self, reply: Reply, umo: str | None = None) -> list:
        """Reply → 消息链组件。图片模式下先用首选引擎，失败换另一个，都不行发文字。"""
        if str(self._cfg("render_mode", "image")) == "image" and cards.build(reply, include_art=False):
            engines = [self._render_local, self._render_remote]
            if str(self._cfg("render_engine", "local")) == "remote":
                engines.reverse()
            with self.timings.measure("出图"):
                for engine in engines:
                    if comp := await engine(reply, umo):
                        return [comp]
        return [Comp.Plain(render.to_text(reply))]

    def _render_label(self) -> str:
        if str(self._cfg("render_mode", "image")) != "image":
            return "纯文字"
        return "图片（本地 Pillow）" if str(self._cfg("render_engine", "local")) != "remote" else "图片（文转图服务）"

    async def _render_local(self, reply: Reply, umo: str | None = None):
        """本地 Pillow 出图，几十毫秒。"""
        try:
            from .core import pilcards  # Pillow 是 AstrBot 自带依赖；放在这里导入，万一缺失也不影响文字

            data = await asyncio.to_thread(pilcards.render, reply, portrait_dir=self.data_dir / "portraits",
                                           show_portraits=self._cfg("show_portraits", True))
        except Exception as e:
            logger.warning(f"[惠惠] 本地出图失败：{e}")
            return None
        return Comp.Image.fromBase64(base64.b64encode(data).decode()) if data else None

    async def _render_remote(self, reply: Reply, umo: str | None = None):
        """AstrBot 文转图服务（网页截图），慢，作备用。"""
        built = await asyncio.to_thread(cards.build, reply, include_art=self._cfg("show_portraits", True))
        if not built:
            return None
        tmpl, data = built
        timeout = float(self._cfg("render_timeout", 8) or 0)
        try:
            coro = self.html_render(tmpl, data, options=cards.RENDER_OPTIONS, umo=umo)
            url = await (asyncio.wait_for(coro, timeout) if timeout > 0 else coro)
            return Comp.Image.fromURL(url)
        except asyncio.TimeoutError:
            logger.warning(f"[惠惠] 文转图服务超过 {timeout:g} 秒")
        except Exception as e:
            logger.warning(f"[惠惠] 文转图服务出图失败：{e}")
        return None

    async def _reply(self, event: AstrMessageEvent, reply: Reply):
        chain = await self._render(reply, event.unified_msg_origin)
        ats = [str(event.get_sender_id())] if reply.at else []
        ats += [u for u in reply.mention if u not in ats]
        if ats:
            first = chain[0]
            if isinstance(first, Comp.Plain):
                first.text = "\n" + first.text
            chain[:0] = [Comp.At(qq=u) for u in ats]
        gid = self._gid(event)
        if gid and reply.allow_quote and not self._text(event).startswith("惠惠管理"):
            try:
                quote = await self._call(self.svc.quote, gid)
                if quote:
                    chain.extend(await self._render(quote, event.unified_msg_origin))
            except Exception as e:
                logger.warning(f"[惠惠] 附加语录失败：{e}")
        return event.chain_result(chain)

    def _usage(self, event: AstrMessageEvent, text: str):
        return event.chain_result([Comp.At(qq=event.get_sender_id()), Comp.Plain("\n" + text)])

    async def _touch(self, event: AstrMessageEvent, gid: str):
        await self._call(self.storage.touch_group, gid, event.unified_msg_origin, self.version)

    # ---------- 玩家指令 ----------

    @filter.regex(r"^惠惠大陆大冒险$")
    async def adventure(self, event: AstrMessageEvent):
        """抓一只惠惠"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        uid, name = self._who(event)
        reply = await self._action(event, self.svc.draw, gid, uid, name)
        if reply.kind == "draw":
            r = reply.data["result"]
            logger.info(f"[惠惠] 群 {gid} 用户 {uid} 抽到 {r.tier} {r.variant}（{reply.data['outcome']} → {r.label}）")
        yield await self._reply(event, reply)

    @filter.regex(r"^(惠惠十连|惠惠大陆大冒险\s*十连)$")
    async def megumi_ten(self, event: AstrMessageEvent):
        """十连：一次抽 10 只，至少一只 SR 以上"""
        async for r in self._multi_draw(event, 10, True):
            yield r

    @filter.regex(r"^惠惠连抽(?:\s.*|\d+\s*次?|次)?$")
    async def megumi_multi(self, event: AstrMessageEvent):
        """连抽：把剩余次数一次抽完（最多 10 次），也可以指定次数"""
        if not self._gid(event):
            return
        n = commands.count(self._text(event)[4:], default=commands.MAX_MULTI, maximum=commands.MAX_MULTI)
        if n is None:
            yield self._usage(event, "用法：惠惠连抽 [次数]（1~10）")
            return
        async for r in self._multi_draw(event, n, False):
            yield r

    async def _multi_draw(self, event: AstrMessageEvent, n: int, strict: bool):
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        uid, name = self._who(event)
        reply = await self._action(event, self.svc.multi, gid, uid, name, n, strict)
        if reply.kind == "multi":
            c = reply.data["counts"]
            logger.info(f"[惠惠] 群 {gid} 用户 {uid} {reply.data['n']} 连："
                        + " ".join(f"{k}×{v}" for k, v in c.items() if v))
        yield await self._reply(event, reply)

    @filter.regex(r"^我的惠惠(?:\s+.*)?$")
    async def my_megumi(self, event: AstrMessageEvent):
        """查看伙伴五维、状态和收藏，可按力量或智力等属性排序"""
        if not (gid := self._gid(event)):
            return
        uid, name = self._who(event)
        query = self._text(event).removeprefix("我的惠惠").strip()
        yield await self._reply(event, await self._call(self.svc.collection, gid, uid, name, query))

    @filter.regex(r"^惠惠(?:锁定|解锁|收藏|取消收藏)(?:\s.*|#?\d+)?$")
    async def megumi_flag(self, event: AstrMessageEvent):
        """锁定、解锁、收藏或取消收藏一只惠惠。"""
        if not (gid := self._gid(event)):
            return
        text = self._text(event)[2:]
        action = "取消收藏" if text.startswith("取消收藏") else text[:2]
        draw_id = commands.card_id(text[len(action):])
        if draw_id is None:
            yield self._usage(event, f"用法：惠惠{action} #编号")
            return
        uid, _ = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.set_flag, gid, uid, draw_id, action))

    @filter.regex(r"^惠惠图鉴$")
    async def megumi_dex(self, event: AstrMessageEvent):
        """已解锁的变体"""
        if not (gid := self._gid(event)):
            return
        uid, name = self._who(event)
        yield await self._reply(event, await self._call(self.svc.dex, gid, uid, name))

    @filter.regex(r"^惠惠排行$")
    async def megumi_rank(self, event: AstrMessageEvent):
        """本群排行"""
        if not (gid := self._gid(event)):
            return
        yield await self._reply(event, await self._call(self.svc.ranking, gid))

    @filter.regex(r"^惠惠详情")
    async def megumi_detail(self, event: AstrMessageEvent):
        """查看任意一只惠惠"""
        if not (gid := self._gid(event)):
            return
        draw_id = commands.card_id(self._text(event)[4:])
        if draw_id is None:
            yield self._usage(event, "用法：惠惠详情 #编号（编号在「我的惠惠」里看）")
            return
        yield await self._reply(event, await self._call(self.svc.detail, gid, draw_id))

    @filter.regex(r"^惠惠立绘")
    async def megumi_portrait(self, event: AstrMessageEvent):
        """单独查看本群伙伴的立绘，适合保存为表情。"""
        if not (gid := self._gid(event)):
            return
        ident = commands.card_id(self._text(event)[4:])
        if ident is None:
            yield self._usage(event, "用法：惠惠立绘 #编号")
            return
        if not self._cfg("show_portraits", True) or self._cfg("render_mode", "image") != "image":
            yield event.plain_result("图片或立绘已关闭，可以用「惠惠详情 #编号」查看档案。")
            return
        row = await self._call(self.storage.get_megumi, gid, ident)
        if row is None:
            yield event.plain_result(f"本群没有编号 #{ident} 的惠惠。")
            return
        try:
            png = await asyncio.to_thread(portraits.standalone, row["result"].portrait, self.data_dir / "portraits")
        except (ImportError, OSError) as exc:
            logger.warning(f"[惠惠] 读取立绘失败：{exc}")
            png = None
        if png:
            yield event.chain_result([Comp.Image.fromBase64(base64.b64encode(png).decode())])
        else:
            yield event.plain_result("这张立绘暂时无法读取，可以用「惠惠详情 #编号」查看档案。")

    @filter.regex(r"^惠惠档案")
    async def megumi_archive(self, event: AstrMessageEvent):
        """惠惠档案 变体名：按历史成长进度解锁设定"""
        if not (gid := self._gid(event)):
            return
        name = self._text(event)[4:].strip()
        if not name:
            yield self._usage(event, "用法：惠惠档案 变体名，例如「惠惠档案 猫娘」")
            return
        uid, _ = self._who(event)
        yield await self._reply(event, await self._call(self.svc.archive, gid, uid, name))

    @filter.regex(r"^惠惠流水(?:\s+.*)?$")
    async def megumi_ledger(self, event: AstrMessageEvent):
        """查看本人在本群的结晶流水。"""
        if not (gid := self._gid(event)):
            return
        page = commands.count(self._text(event)[4:], default=1, maximum=10**9)
        if not page or self._targets(event):
            yield self._usage(event, "用法：惠惠流水 [页码]")
            return
        uid, name = self._who(event)
        yield await self._reply(event, await self._call(self.svc.ledger, gid, uid, name, page))

    @filter.regex(r"^惠惠背包$")
    async def megumi_bag(self, event: AstrMessageEvent):
        """结晶、次数、心愿"""
        if not (gid := self._gid(event)):
            return
        uid, name = self._who(event)
        yield await self._reply(event, await self._call(self.svc.bag, gid, uid, name))

    @filter.regex(r"^惠惠兑换(?:\s.*|\d+\s*次?|次)?$")
    async def megumi_exchange(self, event: AstrMessageEvent):
        """用结晶兑换额外冒险次数"""
        if not (gid := self._gid(event)):
            return
        uid, _ = self._who(event)
        n = commands.count(self._text(event)[4:], default=1, maximum=commands.MAX_EXCHANGE)
        if n is None:
            yield self._usage(event, "用法：惠惠兑换 [次数]（1~20）")
            return
        yield await self._reply(event, await self._action(event, self.svc.exchange, gid, uid, n))

    @filter.regex(r"^惠惠许愿")
    async def megumi_wish(self, event: AstrMessageEvent):
        """许愿下一抽的变体"""
        if not (gid := self._gid(event)):
            return
        name = self._text(event)[4:].strip()
        if not name:
            yield self._usage(event, "用法：惠惠许愿 变体名，例如「惠惠许愿 龙女」（变体名在「惠惠图鉴」里看）")
            return
        uid, _ = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.wish, gid, uid, name))

    @filter.regex(commands.PARTNER_PATTERN)
    async def megumi_partner(self, event: AstrMessageEvent):
        """伙伴养成、喂养、特训、换装、性格、邀请函与道具。"""
        if not (gid := self._gid(event)):
            return
        parsed = commands.partner(self._text(event))
        if not parsed:
            yield self._usage(event, "用法：惠惠养成 #编号、惠惠邀请函。详见「惠惠帮助 养成」。")
            return
        uid, _ = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.partner, gid, uid, *parsed))

    @filter.regex(commands.STAR_PATTERN)
    async def megumi_stars(self, event: AstrMessageEvent):
        """比较候选资质、调整特质和兼容旧版指令"""
        if not (gid := self._gid(event)):
            return
        parsed = commands.star(self._text(event))
        if not parsed:
            yield self._usage(event, "用法：惠惠邀请函、惠惠资质 #编号。详见「惠惠帮助 养成」。")
            return
        uid, _ = self._who(event)
        action, i, option = parsed
        if action in ("性格重塑", "潜能开发"):
            reply = await self._action(event, self.svc.reroll, gid, uid, i, action)
        else:
            reply = await self._action(event, self.svc.star_action, gid, uid, action, i, option)
        yield await self._reply(event, reply)

    @filter.regex(r"^惠惠(?:重铸|洗练|洗炼)")
    async def megumi_reroll(self, event: AstrMessageEvent):
        """生成候选五维，确认继承后才替换"""
        if not (gid := self._gid(event)):
            return
        draw_id = commands.card_id(self._text(event)[4:])
        if draw_id is None:
            yield self._usage(event, "用法：惠惠洗练 #编号（编号在「我的惠惠」里看）")
            return
        uid, _ = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.reroll, gid, uid, draw_id))

    @filter.regex(r"^惠惠分解")
    async def megumi_decompose(self, event: AstrMessageEvent):
        """分解成结晶"""
        if not (gid := self._gid(event)):
            return
        draw_id, confirmed = commands.decompose(self._text(event)[4:])
        if draw_id is None:
            yield self._usage(event, "用法：惠惠分解 #编号（珍稀或培养过的伙伴按提示加「确认」）")
            return
        uid, _ = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.decompose, gid, uid, draw_id, confirmed))

    @filter.regex(r"^惠惠(?:派遣推荐|派遣状态|自动派遣)$")
    async def megumi_routes(self, event: AstrMessageEvent):
        """查看派遣推荐、当前进度或自动派遣。"""
        if not (gid := self._gid(event)):
            return
        uid, _ = self._who(event)
        text = self._text(event)
        if text == "惠惠派遣状态":
            reply = await self._call(self.svc.dispatch_status, gid, uid)
        elif text == "惠惠自动派遣":
            reply = await self._action(event, self.svc.plan_dispatch, gid, uid, True)
        else:
            reply = await self._call(self.svc.plan_dispatch, gid, uid)
        yield await self._reply(event, reply)

    @filter.regex(r"^惠惠派遣(?!推荐|状态)")
    async def megumi_dispatch(self, event: AstrMessageEvent):
        """派惠惠去冒险：惠惠派遣 #编号 [区域]"""
        if not (gid := self._gid(event)):
            return
        uid, _ = self._who(event)
        draw_id, region = commands.dispatch(self._text(event)[4:])
        if draw_id is None:
            yield await self._reply(event, await self._call(self.svc.dispatch_usage, gid, uid))
            return
        yield await self._reply(event, await self._action(
            event, self.svc.dispatch, gid, uid, draw_id, region))

    @filter.regex(r"^惠惠地图$")
    async def megumi_map(self, event: AstrMessageEvent):
        """惠惠大陆地图与探索进度"""
        if not (gid := self._gid(event)):
            return
        uid, name = self._who(event)
        reply = await self._call(self.svc.world_map, gid, uid, name)
        if str(self._cfg("render_mode", "image")) == "image":
            try:
                from .core import mapimg  # Pillow 是 AstrBot 自带依赖；放在这里导入，万一缺失也不影响其他指令

                with self.timings.measure("出图"):
                    map_data, named = await asyncio.to_thread(mapimg.render_bytes, reply.data, self.data_dir.parent.parent)
                yield event.chain_result([
                    Comp.At(qq=event.get_sender_id()),
                    Comp.Image.fromBase64(base64.b64encode(map_data).decode()),
                    Comp.Plain(mapimg.legend(reply.data, named)),
                ])
                return
            except Exception as e:
                logger.warning(f"[惠惠] 地图出图失败，改用文字：{e}")
        reply = Reply("map", reply.data)
        yield event.chain_result([Comp.At(qq=event.get_sender_id()), Comp.Plain("\n" + render.to_text(reply))])

    @filter.regex(r"^惠惠(?:收获|一键收获(?:\s*再派遣)?)$")
    async def megumi_harvest(self, event: AstrMessageEvent):
        """领取冒险奖励"""
        if not (gid := self._gid(event)):
            return
        uid, _ = self._who(event)
        again = self._text(event).endswith("再派遣")
        yield await self._reply(event, await self._action(event, self.svc.harvest, gid, uid, again))

    @filter.regex(r"^惠惠对决")
    async def megumi_duel(self, event: AstrMessageEvent):
        """惠惠对决 @某人 [#编号]"""
        if not (gid := self._gid(event)):
            return
        targets = self._targets(event)
        text = self._text(event)[4:].strip()
        my_id = commands.card_id(text)
        if len(targets) != 1 or (text and my_id is None):
            yield event.plain_result("用法：惠惠对决 @某人，可以加 #编号 指定出战的惠惠")
            return
        uid, name = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.duel, gid, uid, name, targets[0], my_id))

    @filter.regex(r"^惠惠赠送")
    async def megumi_gift(self, event: AstrMessageEvent):
        """惠惠赠送 #编号 @某人"""
        if not (gid := self._gid(event)):
            return
        targets = self._targets(event)
        draw_id = commands.card_id(self._text(event)[4:])
        if len(targets) != 1 or draw_id is None:
            yield event.plain_result("用法：惠惠赠送 #编号 @某人")
            return
        uid, _ = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.gift, gid, uid, draw_id, targets[0]))

    @filter.regex(r"^惠惠任务$")
    async def megumi_tasks(self, event: AstrMessageEvent):
        """每日任务进度"""
        if not (gid := self._gid(event)):
            return
        uid, name = self._who(event)
        yield await self._reply(event, await self._call(self.svc.tasks, gid, uid, name))

    @filter.regex(r"^惠惠成就$")
    async def megumi_achievements(self, event: AstrMessageEvent):
        """成就列表"""
        if not (gid := self._gid(event)):
            return
        uid, name = self._who(event)
        yield await self._reply(event, await self._call(self.svc.achievements, gid, uid, name))

    @filter.regex(r"^惠惠称号")
    async def megumi_title(self, event: AstrMessageEvent):
        """佩戴称号"""
        if not (gid := self._gid(event)):
            return
        uid, _ = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.set_title, gid, uid, self._text(event)[4:]))

    @filter.regex(r"^惠惠日报$")
    async def megumi_report(self, event: AstrMessageEvent):
        """昨日出货统计"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        day = (self._now().date() - timedelta(days=1)).isoformat()
        reply = await self._call(self.svc.report, gid, day)
        if reply is None:
            yield event.plain_result("昨天本群没有人冒险。")
            return
        yield await self._reply(event, reply)

    @filter.regex(r"^惠惠(?:(?:世界)?[Bb][Oo][Ss][Ss]|首领|讨伐榜|讨伐(?:\s.*|#.*)?)$")
    async def megumi_boss(self, event: AstrMessageEvent):
        """每周世界 BOSS，惠惠讨伐自动出战或指定一至三只空闲伙伴"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        uid, name = self._who(event)
        text = event.get_message_str().strip()
        team = None
        if text.startswith("惠惠讨伐") and text != "惠惠讨伐榜":
            team = commands.boss_team(text[4:])
            if team is None or self._targets(event):
                yield self._usage(event, "用法：惠惠讨伐 或 惠惠讨伐 #1 #2 #3，请勿重复编号。")
                return
        reply = await self._action(event, self.svc.boss, gid, uid, name, team)
        yield await self._reply(event, reply)

    @filter.regex(r"^惠惠主页(?:\s+.*|@.*)?$")
    async def megumi_profile(self, event: AstrMessageEvent):
        """查看自己或一位群友的冒险者主页"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        targets = self._targets(event)
        if self._text(event) != "惠惠主页" or len(targets) > 1:
            yield self._usage(event, "惠惠主页 [@某人]")
            return
        uid, name = (targets[0], "") if targets else self._who(event)
        yield await self._reply(event, await self._call(self.svc.profile, gid, uid, name))

    @filter.regex(r"^惠惠台词(?:\s+.*|#?\d+)?$")
    async def megumi_voice_book(self, event: AstrMessageEvent):
        """查看自己伙伴的已解锁台词"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        uid, _ = self._who(event)
        i = commands.card_id(self._text(event)[4:])
        if i is None:
            yield self._usage(event, "惠惠台词 #编号")
            return
        yield await self._reply(event, await self._call(self.svc.voice_book, gid, uid, i))

    @filter.regex(r"^惠惠(?:互动|送礼)(?:\s+.*|#?\d+)?$")
    async def megumi_interact(self, event: AstrMessageEvent):
        """和自己的伙伴互动或送礼，提升羁绊"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        text = self._text(event)
        i = commands.card_id(text[4:])
        if i is None or self._targets(event):
            yield self._usage(event, "惠惠互动 #编号 / 惠惠送礼 #编号")
            return
        uid, _ = self._who(event)
        reply = await self._action(event, self.svc.interact, gid, uid, i, text.startswith("惠惠送礼"))
        yield await self._reply(event, reply)

    @filter.regex(r"^惠惠(?:研究院|科技|研究|共研|研发|撤研|投票)(?:\s+.*|#?\d+)?$")
    async def megumi_research(self, event: AstrMessageEvent):
        """查看研究院、建造升级、投票或选课题、共研、派驻或撤回队员"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        text = self._text(event)[2:]
        action = "研究院" if text.startswith("研究院") else text[:2]
        arg = text[len(action):].strip()
        if action in ("研究院", "科技"):
            if arg not in ("", "建造", "升级"):
                yield self._usage(event, "惠惠研究院 [建造/升级] · 惠惠研究 科技名")
                return
            action, arg = arg or "研究院", ""
        uid, name = self._who(event)
        reply = await self._action(event, self.svc.research, gid, uid, name, action, arg)
        yield await self._reply(event, reply)

    # ---------- 惠惠领域（共建） ----------

    @filter.regex(commands.TOWN_PATTERN)
    async def megumi_town(self, event: AstrMessageEvent):
        """扩建、自动建造、农场、学院、神秘商店、远征、纪念馆和每周建设任务"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        parsed = commands.town(event.get_message_str())
        if not parsed or self._targets(event):
            yield self._usage(event, "用法请查看「惠惠帮助 经营」，无需 @ 其他人。")
            return
        uid, name = self._who(event)
        reply = await self._action(event, self.svc.town, gid, uid, name, *parsed)
        yield await self._reply(event, reply)

    @filter.regex(r"^惠惠共建$")
    async def megumi_cobuild(self, event: AstrMessageEvent):
        """每天一次，给本群领域正在建的建筑加建造值"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        uid, name = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.cobuild, gid, uid, name))

    @filter.regex(r"^惠惠领域$")
    async def megumi_domain(self, event: AstrMessageEvent):
        """本群惠惠领域：建筑进度、全群加成、贡献榜"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        uid, name = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.domain, gid, uid, name))

    @filter.regex(r"^惠惠建造")
    async def megumi_build(self, event: AstrMessageEvent):
        """惠惠建造 #编号：派惠惠去领域当建筑工"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        uid, _ = self._who(event)
        draw_id = commands.card_id(self._text(event)[4:])
        if draw_id is None:
            yield await self._reply(event, await self._call(self.svc.builder_usage, gid, uid))
            return
        yield await self._reply(event, await self._action(event, self.svc.assign_builder, gid, uid, draw_id))

    @filter.regex(r"^惠惠收工")
    async def megumi_recall(self, event: AstrMessageEvent):
        """惠惠收工 #编号：叫建筑工回来"""
        if not (gid := self._gid(event)):
            return
        uid, _ = self._who(event)
        draw_id = commands.card_id(self._text(event)[4:])
        if draw_id is None:
            yield await self._reply(event, await self._call(self.svc.recall_usage, gid, uid))
            return
        yield await self._reply(event, await self._action(event, self.svc.recall_builder, gid, uid, draw_id))

    # ---------- 惠惠酒馆 ----------

    @filter.regex(r"^惠惠酒馆$")
    async def megumi_tavern(self, event: AstrMessageEvent):
        """惠惠酒馆：今天来投奔的惠惠，花结晶招募"""
        if not (gid := self._gid(event)):
            return
        await self._touch(event, gid)
        uid, name = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.tavern, gid, uid, name))

    @filter.regex(r"^惠惠酒馆\s*刷新$")
    async def megumi_tavern_refresh(self, event: AstrMessageEvent):
        """惠惠酒馆换一批：先用免费次数，用完后花结晶"""
        if not (gid := self._gid(event)):
            return
        uid, name = self._who(event)
        yield await self._reply(event, await self._action(event, self.svc.tavern_refresh, gid, uid, name))

    @filter.regex(r"^惠惠招募")
    async def megumi_recruit(self, event: AstrMessageEvent):
        """惠惠招募 栏位号：在惠惠酒馆招募一位"""
        if not (gid := self._gid(event)):
            return
        uid, name = self._who(event)
        no = commands.card_id(self._text(event)[4:])
        yield await self._reply(event, await self._action(event, self.svc.tavern_recruit, gid, uid, name, no))

    @filter.regex(r"^惠惠帮助(\s*\S+)?$")
    async def megumi_help(self, event: AstrMessageEvent):
        """指令目录；「惠惠帮助 领域」看某一类的详细指令"""
        if not self._gid(event):
            return
        yield event.plain_result(render.help_text(self._text(event).removeprefix("惠惠帮助")))

    # ---------- 管理指令 ----------

    @filter.regex(r"^惠惠管理(\s+.*)?$")
    async def megumi_admin(self, event: AstrMessageEvent):
        """惠惠管理 开启|关闭|状态|统计|测速|玩家|概率模拟|性能|自检|备份|流水|发放次数|发放结晶|重置次数|删除"""
        gid = str(event.get_group_id() or "")
        if not gid:
            return
        enabled = gid in self._whitelist()
        if not self._is_manager(event):
            if enabled:
                yield event.plain_result("只有管理员可以使用惠惠管理指令。")
            return  # 未启用的群里对普通成员保持沉默

        args = self._text(event).removeprefix("惠惠管理").split()
        action = args[0] if args else "状态"
        targets = self._targets(event)

        if action in ("玩家", "概率模拟", "性能") and not enabled:
            return
        if action == "玩家":
            if len(args) != 1 or len(targets) != 1:
                yield event.plain_result("用法：惠惠管理 玩家 @某人")
                return
            yield await self._reply(event, await self._call(self.svc.player_report, gid, targets[0]))
        elif action == "概率模拟":
            n = commands.count(" ".join(args[1:]), default=10000, maximum=diagnostics.MAX_TRIALS)
            if not n or targets:
                yield event.plain_result("用法：惠惠管理 概率模拟 [1~100000]")
                return
            if self._simulation.locked():
                yield event.plain_result("已有模拟正在运行，请稍后再试。")
                return
            async with self._simulation:
                result = await asyncio.to_thread(diagnostics.simulate, self.svc.settings, self.templates,
                                                 self._now().date(), n)
            yield event.plain_result(result)
        elif action == "性能":
            if not event.is_admin():
                yield event.plain_result("只有 AstrBot 管理员可以查看全局性能。")
            elif len(args) != 1 or targets:
                yield event.plain_result("用法：惠惠管理 性能")
            else:
                yield event.plain_result(self.timings.report(self.data_dir / "megumi.db"))
        elif action == "开启":
            if enabled:
                yield event.plain_result("本群已经开启惠惠大陆大冒险。")
                return
            self.config["group_whitelist"] = [*self._whitelist(), gid]
            self.config.save_config()
            await self._touch(event, gid)
            yield event.plain_result("已开启！发送「惠惠大陆大冒险」开始抓惠惠，「惠惠帮助」查看指令。")
        elif action == "关闭":
            if not enabled:
                yield event.plain_result("本群本来就没有开启。")
                return
            self.config["group_whitelist"] = [g for g in self._whitelist() if g != gid]
            self.config.save_config()
            yield event.plain_result("已关闭本群的惠惠大陆大冒险，数据会保留，重新开启后可以继续。")
        elif action == "状态":
            limit = await self._call(self.svc.daily_limit, gid)
            domain_line = await self._call(self.svc.domain_status, gid)
            pity = int(self._cfg("pity_threshold", 80))
            yield event.plain_result(
                f"本群状态：{'已开启' if enabled else '未开启'}\n"
                f"每日次数：{limit if limit > 0 else '不限'} · 冷却 {self._cfg('cooldown_seconds', 10)} 秒\n"
                f"保底：{f'{pity} 抽内保底 SSR 或 UR' if pity > 0 else '关闭'}\n"
                f"稀有度权重 R/SR/SSR：{self._cfg('rate_r', 83.5)}/{self._cfg('rate_sr', 15)}/{self._cfg('rate_ssr', 1.5)}"
                f" · 隐藏款 UR {self._cfg('hidden_rate', 0.2)}%\n"
                f"出图模式：{self._render_label()} · "
                f"日报：{self._cfg('daily_report_time', '09:00') if self._cfg('daily_report', True) else '关闭'}\n"
                f"{domain_line}\n"
                f"你的身份：{'AstrBot 管理员' if event.is_admin() else '群主/群管理员'}"
            )
        elif action in ("自检", "备份"):
            if not event.is_admin():
                yield event.plain_result("只有 AstrBot 管理员可以执行全局自检和备份。")
                return
            if len(args) != 1 or targets:
                yield event.plain_result(f"用法：惠惠管理 {action}")
                return
            if action == "自检":
                result = await self._call(maintenance.self_check, self.storage, TEMPLATES_PATH, self._cfg, logger)
            else:
                try:
                    path = await self._call(maintenance.manual_backup, self.storage,
                                            self.data_dir / "backups", self._now())
                    result = f"备份完成，已在服务器上校验。文件名为 {path.name}"
                except Exception as exc:
                    logger.warning(f"[惠惠] 手动备份失败：{exc}")
                    result = "备份失败，请检查服务器日志和剩余空间。"
            yield event.plain_result(result)
        elif action == "流水":
            page = commands.count(" ".join(args[1:]), default=1, maximum=10**9)
            if not page or len(targets) != 1:
                yield event.plain_result("用法：惠惠管理 流水 [页码] @某人")
                return
            yield await self._reply(event, await self._call(self.svc.ledger, gid, targets[0], "", page))
        elif action in ("发放次数", "发放结晶"):
            n = commands.count(" ".join(args[1:]), maximum=commands.MAX_GRANT)
            if not targets or not n:
                yield event.plain_result(f"用法：惠惠管理 {action} 数量 @某人")
                return
            reply = await self._action(event, self.svc.grant, gid, targets, action[2:], n, str(event.get_sender_id()))
            yield await self._reply(event, reply)
        elif action == "重置次数":
            if not targets:
                yield event.plain_result("用法：惠惠管理 重置次数 @某人")
                return
            yield await self._reply(event, await self._action(event, self.svc.reset_today, gid, targets))
        elif action == "统计":
            yield await self._reply(event, await self._call(self.svc.stats, gid))
        elif action == "测速":
            try:
                from .core import bench

                text = await asyncio.to_thread(bench.run, self.templates)
            except Exception as e:
                logger.warning(f"[惠惠] 测速失败：{e}")
                text = f"测速失败：{e}"
            yield event.plain_result(text + f"\n当前出图模式：{self._render_label()}")
        elif action == "更新公告":
            ver = (args[1] if len(args) > 1 else self.version).removeprefix("v")
            if ver not in self.changelog:
                yield event.plain_result(f"更新日志里没有 v{ver}。")
                return
            if ver == self.version:
                await self._call(self.storage.set_notice_version, gid, ver)
            yield event.plain_result(self._notice_text(ver, self.changelog[ver]))
        elif action == "删除":
            draw_id = commands.card_id(" ".join(args[1:]))
            if draw_id is None:
                yield event.plain_result("用法：惠惠管理 删除 #编号")
                return
            yield await self._reply(event, await self._action(event, self.svc.admin_delete, gid, draw_id))
        else:
            yield event.plain_result(
                "用法：惠惠管理 开启 | 关闭 | 状态 | 统计 | 测速 | 更新公告 [版本号] | 发放次数 N @某人 | 发放结晶 N @某人"
                " | 重置次数 @某人 | 删除 #编号 | 玩家 @某人 | 流水 @某人 | 概率模拟 [次数] | 性能 | 自检 | 备份")

    # ---------- 后台维护 ----------

    async def _push(self, umo: str, reply: Reply) -> bool:
        chain = MessageChain(chain=await self._render(reply, umo))
        return await self.context.send_message(umo, chain) is not False

    async def _enabled_groups(self) -> list[dict]:
        whitelist = set(self._whitelist())
        return [g for g in await self._call(self.storage.groups) if g["group_id"] in whitelist]


    def _report_time(self) -> dtime:
        try:
            h, m = str(self._cfg("daily_report_time", "09:00")).split(":")
            return dtime(int(h), int(m))
        except Exception:
            return dtime(9, 0)

    async def _report_loop(self):
        ticks = 0
        while True:
            try:
                await asyncio.sleep(60)
                try:
                    await asyncio.to_thread(self._backup_once_a_day)
                except Exception as e:
                    logger.error(f"[惠惠] 数据库备份出错：{e}")
                if not self._notice_done:
                    try:
                        await self._send_update_notices()
                    except Exception as e:
                        logger.error(f"[惠惠] 发送更新公告出错：{e}")
                ticks += 1
                if ticks % DOMAIN_TICK_MINUTES == 0:
                    try:
                        await self._settle_domains()
                    except Exception as e:
                        logger.error(f"[惠惠] 惠惠领域结算出错：{e}")
                if self._cfg("daily_report", True):
                    await self._send_reports()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[惠惠] 日报发送出错：{e}")

    def _notice_text(self, version: str, items: list[str]) -> str:
        return notice.compose(str(self._cfg("update_notice_text", "") or ""), version, items)

    async def _send_update_notices(self):
        """插件升级后，给每个还没收到这一版公告的群发一次（插件加载一分钟后开始，发不出去就每分钟重试）。"""
        if not self.version:
            self._notice_done = True
            return
        pending = [
            g for g in await self._enabled_groups()
            if g["umo"] and g.get("notice_version") != self.version
        ]
        enabled = bool(self._cfg("update_notice", True))
        left = 0
        for g in pending:
            gid, last = g["group_id"], g.get("notice_version") or ""
            newer = not last or notice.version_key(self.version) > notice.version_key(last)
            if enabled and newer:
                text = self._notice_text(self.version, notice.notes_since(self.changelog, last, self.version))
                try:
                    ok = await self.context.send_message(g["umo"], MessageChain(chain=[Comp.Plain(text)]))
                except Exception as e:
                    logger.warning(f"[惠惠] 群 {gid} 的更新公告发送失败：{e}")
                    ok = False
                if ok is False:
                    tries = self._notice_tries[gid] = self._notice_tries.get(gid, 0) + 1
                    if tries < MAX_TRIES:
                        left += 1
                        continue
                    logger.warning(f"[惠惠] 群 {gid} 的 v{self.version} 更新公告重试 {tries} 次都没发出去，不再重试")
                else:
                    logger.info(f"[惠惠] 已向群 {gid} 发送 v{self.version} 更新公告")
            # 关闭公告、版本回退或已经发出，都记成这一版处理过了，以后不再补发
            await self._call(self.storage.set_notice_version, gid, self.version)
        self._notice_done = left == 0

    async def _settle_domains(self):
        await self.jobs.settle(await self._enabled_groups())

    async def _send_reports(self):
        now = self._now()
        if now.time() >= self._report_time():
            await self.jobs.reports(await self._enabled_groups(), now)
