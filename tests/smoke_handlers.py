"""容器内冒烟测试：用假事件把全部指令跑一遍，验证文案、卡片与落盘。

需要 AstrBot 环境（在容器里运行）：

    ASTRBOT_ROOT=/tmp/astrbot_smoke python \\
        /AstrBot/data/plugins/astrbot_plugin_stock_market/tests/smoke_handlers.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

# 每次都用全新的临时根目录，避免上一次运行的账本影响结果、也避免写进线上数据
os.environ["ASTRBOT_ROOT"] = tempfile.mkdtemp(prefix="astrbot_smoke_")

PLUGIN_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_DIR.parent))

from astrbot.api.message_components import At  # noqa: E402
from astrbot_plugin_stock_market.main import StockMarketPlugin  # noqa: E402

try:  # 消息按钮组件只有 AstrBot >= 4.29.4 才有
    from astrbot.api.message_components import (  # noqa: E402
        ActionRow,
        ButtonInteraction,
        Image,
        Plain,
    )

    BUTTONS_OK = True
except Exception:  # pragma: no cover - 老版本 AstrBot
    ActionRow = ButtonInteraction = Image = Plain = None  # type: ignore[assignment]
    BUTTONS_OK = False


class Result(dict):
    """模拟 AstrBot 的 MessageEventResult：dict 载荷 + .chain 组件列表。"""

    def __init__(self, payload: dict, chain: list) -> None:
        super().__init__(payload)
        self.chain = list(chain)


class FakeEvent:
    def __init__(
        self,
        gid: str = "123456",
        uid: str = "10001",
        admin: bool = False,
        ats: list | None = None,
        self_id: str = "1400221724",
        platform: str = "aiocqhttp",
        interaction=None,
    ) -> None:
        self.gid = gid
        self.uid = uid
        self.admin = admin
        self.ats = ats or []
        self.self_id = self_id
        self.platform = platform
        self.interaction = interaction

    def get_group_id(self) -> str:
        return self.gid

    def get_sender_id(self) -> str:
        return self.uid

    def get_self_id(self) -> str:
        return self.self_id

    def is_admin(self) -> bool:
        return self.admin

    def get_sender_name(self) -> str:
        return f"用户{self.uid}"

    def get_messages(self) -> list:
        return self.ats

    def get_platform_name(self) -> str:
        return self.platform

    def get_platform_id(self) -> str:
        return self.platform

    def is_button_interaction(self) -> bool:
        return self.interaction is not None

    def get_button_interaction(self):
        return self.interaction

    def plain_result(self, text: str) -> Result:
        return Result({"type": "text", "text": text}, [Plain(text)] if BUTTONS_OK else [])

    def image_result(self, path: str) -> Result:
        file = Path(path)
        payload = {"type": "image", "path": str(file), "size": file.stat().st_size}
        # AstrBot >= 4.29 的 Image 是 file 字段；旧版本用 path，这里两种都兼容
        image = Image(file=str(file)) if BUTTONS_OK else None
        chain = [image] if image is not None else []
        return Result(payload, chain)

    def chain_result(self, chain: list) -> Result:
        return Result({"type": "chain"}, list(chain))


async def main() -> int:
    # 两套白名单故意给不同的人：10001 管 give/clear，10002 管改名
    # 主流程走本地模拟行情，断言不依赖网络与真实价格；真实行情+外汇放在后面单独一段
    plugin = StockMarketPlugin(  # type: ignore[arg-type]
        None,
        {"market_admins": ["10001"], "rename_admins": ["10002"], "data_source": "simulated"},
    )
    cfg = plugin._cfg()
    namespace = "group_123456"
    event = FakeEvent(admin=True)
    failures = []

    async def call(name: str, *rest: str):
        return await getattr(plugin, f"_cmd_{name}")(event, namespace, cfg, list(rest))

    def check(name: str, result, expect_type: str = "text") -> dict:
        items = list(result) if isinstance(result, (list, tuple)) else [result]
        first = items[0]
        ok = first.get("type") == expect_type or (
            expect_type == "text" and first.get("type") == "chain"
        )
        if expect_type == "image":
            ok = ok and first.get("size", 0) > 1000
        body = first.get("text") or "".join(
            getattr(comp, "text", "") for comp in getattr(first, "chain", []) if isinstance(comp, Plain)
        )
        detail = (body.splitlines()[0] if body else "(空)") if expect_type == "text" else f"{first.get('size')} bytes"
        print(("OK   " if ok else "FAIL ") + f"{name}: {detail}")
        if not ok:
            failures.append(name)
        return first

    check("开户", await call("open"))
    buy = await call("buy", "ST001", "50")
    check("买入", buy)
    if "99,499.50" not in buy["text"]:
        failures.append("买入金额")
        print("FAIL 买入金额与截图不一致:", buy["text"])
    check("行情", await call("quote"), "image")
    check("持仓", await call("position"), "image")
    check("限价买单", await call("limit_buy", "ST002", "10", "5.00"))
    check("挂单", await call("orders"))
    check("新闻", await call("news"))
    check("走势", await call("chart", "ST001"), "image")
    check("帮助", await call("help"), "image")

    if BUTTONS_OK:
        # aiocqhttp（OneBot 11）渲染不了按钮，不能挂 ActionRow，否则群里会多一条
        # 「[Button unavailable] 行情」噪声
        naq = await call("quote")
        na_items = naq if isinstance(naq, list) else [naq]
        na_rows = [
            comp
            for item in na_items
            for comp in getattr(item, "chain", [])
            if isinstance(comp, ActionRow)
        ]
        print(("OK   " if not na_rows else "FAIL ") + f"aiocqhttp 不挂按钮: {len(na_rows)} 行")
        if na_rows:
            failures.append("aiocqhttp按钮")

        # 卡片按钮：QQ 官方平台上行情卡（图片）+ 按钮行（chain），按钮 id 可路由
        btn_event = FakeEvent(admin=True, platform="qq_official")
        q = await plugin._cmd_quote(btn_event, namespace, cfg, [])
        items = q if isinstance(q, list) else [q]
        rows = [
            comp
            for item in items
            for comp in getattr(item, "chain", [])
            if isinstance(comp, ActionRow)
        ]
        ok = bool(rows) and len(rows[0].buttons) == 5 and rows[0].buttons[0].id == "stock:quote"
        print(("OK   " if ok else "FAIL ") + f"行情卡按钮行: {[b.id for b in rows[0].buttons] if rows else '无'}")
        if not ok:
            failures.append("按钮行")

        handlers = {
            name: hasattr(plugin, name)
            for name in ("on_stock_button", "_route_button", "_panel")
        }
        print(("OK   " if all(handlers.values()) else "FAIL ") + f"按钮回调注册: {handlers}")
        if not all(handlers.values()):
            failures.append("按钮回调")

        # QQ 官方：纯文字回退要带可点指令链
        text_plugin = StockMarketPlugin(  # type: ignore[arg-type]
            None, {"data_source": "simulated", "render_cards": False}
        )
        tcfg = text_plugin._cfg()
        t_ev = FakeEvent(uid="10009", platform="qq_official")
        await text_plugin._cmd_open(t_ev, "group_text", tcfg, [])
        tq = await text_plugin._cmd_quote(t_ev, "group_text", tcfg, [])
        chain = getattr(tq[-1] if isinstance(tq, list) else tq, "chain", [])
        body = "\n".join(getattr(c, "text", "") for c in chain if isinstance(c, Plain))
        ok = any(isinstance(c, ActionRow) for c in chain) and "<qqbot-cmd-input" in body
        print(("OK   " if ok else "FAIL ") + "文字回退附按钮+指令链")
        if not ok:
            failures.append("文字指令链")

        # 按钮点击：只回文字，且不再挂按钮（避免点一次长一条）
        click = FakeEvent(
            platform="qq_official",
            interaction=ButtonInteraction(action_id="stock:quote", interaction_id="i-1"),
        )
        clicked = await plugin._cmd_quote(click, namespace, cfg, [])
        ok = isinstance(clicked, dict) and clicked.get("type") == "text"
        print(("OK   " if ok else "FAIL ") + "按钮点击回文字")
        if not ok:
            failures.append("按钮点击")
    else:
        print("SKIP 消息交互：当前 AstrBot 无按钮组件（需 >= 4.29.4）")
    check("改名", await plugin._cmd_rename(FakeEvent(uid="10002"), namespace, cfg, ["ST001", "星辰科技"]))
    check("卖出", await call("sell", "ST001", "20"))
    check("成交", await call("trades"))
    check("撤单", await call("cancel", "1"))
    check("签到", await call("checkin"))
    check("排行", await call("rank"), "image")
    check("盈亏", await call("profit"), "image")
    check("db", await call("gamble", "100"))
    check("融资买入", await call("margin_buy", "ST003", "10", "2"))
    check("杠杆查询", await call("leverage"))
    check("还债", await call("repay"))

    # 补助：资产充足时应当被拒绝
    try:
        await call("relief")
    except Exception as exc:  # noqa: BLE001
        print(f"OK   补助拒绝: {exc}")
    else:
        failures.append("补助")
        print("FAIL 补助在资产充足时不应发放")

    # 抢劫需要目标已开户
    check("目标开户", await plugin._cmd_open(FakeEvent(uid="10003"), namespace, cfg, []))
    check("抢劫", await call("rob", "10003"))
    check("转账", await call("transfer", "10003", "100"))
    # @ 转账：AstrBot 会把 @ 一起渲染进 message_str（「@昵称(QQ号)」），金额不能被它污染；
    # 前面的 @机器人 也不能被当成转账目标
    at_event = FakeEvent(uid="10001", ats=[At(qq="1400221724", name="机器人"), At(qq="10003", name="目标")])
    at_res = await plugin._cmd_transfer(at_event, namespace, cfg, ["@机器人(1400221724)", "@目标(10003)", "1"])
    check("转账(@)", at_res)
    if "1.00 元" not in at_res.get("text", ""):
        failures.append("转账(@金额)")
        print("FAIL @ 转账金额解析:", at_res.get("text", ""))
    # 昵称带空格时 @ 文本会被拆成多段，金额仍必须是最后一段
    spaces = await plugin._cmd_transfer(
        FakeEvent(uid="10001", ats=[At(qq="10003", name="目 标")]),
        namespace,
        cfg,
        ["@目", "标(10003)", "2"],
    )
    check("转账(@昵称带空格)", spaces)
    if "2.00 元" not in spaces.get("text", ""):
        failures.append("转账(@昵称带空格)")
        print("FAIL @ 昵称带空格时金额解析:", spaces.get("text", ""))
    check("give", await call("give", "10003", "50"))
    check("give自己", await call("give", "10001", "10"))
    check("清零", await call("clear", "10003"))

    # 股市管理员名单独立于 AstrBot：10003 即使是 AstrBot 管理员也应被拒绝
    try:
        await plugin._cmd_give(FakeEvent(uid="10003", admin=True), namespace, cfg, ["10001", "10"])
    except Exception as exc:  # noqa: BLE001
        print(f"OK   give权限拒绝: {exc}")
    else:
        failures.append("give权限")
        print("FAIL AstrBot 管理员不应自动获得股市管理员权限")

    # 改名只看改名白名单：AstrBot 管理员不行，give/clear 白名单成员也不行
    for uid, admin, label in (("10003", True, "AstrBot 管理员"), ("10001", False, "give 管理员")):
        try:
            await plugin._cmd_rename(FakeEvent(uid=uid, admin=admin), namespace, cfg, ["ST002", "测试名"])
        except Exception as exc:  # noqa: BLE001
            print(f"OK   改名权限拒绝({label}): {exc}")
        else:
            failures.append(f"改名权限{uid}")
            print(f"FAIL {label}不应自动获得改名权限")

    # 反向：改名白名单成员不能 give / clear
    try:
        await plugin._cmd_give(FakeEvent(uid="10002"), namespace, cfg, ["10001", "10"])
    except Exception as exc:  # noqa: BLE001
        print(f"OK   give权限拒绝(改名管理员): {exc}")
    else:
        failures.append("give权限2")
        print("FAIL 改名管理员不应自动获得 give 权限")

    # 别名解析：走真实入口，确认「/股市 transfer ...」能分发到 transfer
    async for res in plugin.market(event, "transfer 10003 1"):
        check("指令分发 transfer", res)

    # 销户：自己销自己、有持仓拒绝、管理员可代办、非管理员不能动别人
    ns_close = "group_close"
    u_self = FakeEvent(gid="777777", uid="30001")
    check("销户目标开户", await plugin._cmd_open(u_self, ns_close, cfg, []))
    check("销户(自己)", await plugin._cmd_close_account(u_self, ns_close, cfg, []))
    reopened = await plugin._cmd_open(u_self, ns_close, cfg, [])
    check("销户后重新开户", reopened)
    if "100,000.00" not in reopened.get("text", ""):
        failures.append("销户后初始资金")
        print("FAIL 重新开户应照常发初始资金:", reopened.get("text", ""))

    u_hold = FakeEvent(gid="777777", uid="30002")
    await plugin._cmd_open(u_hold, ns_close, cfg, [])
    await plugin._cmd_buy(u_hold, ns_close, cfg, ["ST001", "10"])
    try:
        await plugin._cmd_close_account(u_hold, ns_close, cfg, [])
    except Exception as exc:  # noqa: BLE001
        print(f"OK   销户拒绝(有持仓): {exc}")
    else:
        failures.append("销户持仓拦截")
        print("FAIL 有持仓时不应允许销户")

    u_other = FakeEvent(gid="777777", uid="30003")
    await plugin._cmd_open(u_other, ns_close, cfg, [])
    try:
        await plugin._cmd_close_account(u_hold, ns_close, cfg, ["30003"])
    except Exception as exc:  # noqa: BLE001
        print(f"OK   销户拒绝(非管理员): {exc}")
    else:
        failures.append("销户权限")
        print("FAIL 非管理员不应能给别人销户")
    check("销户(管理员代办)", await plugin._cmd_close_account(event, ns_close, cfg, ["30003"]))

    data_file = (
        Path(os.environ["ASTRBOT_ROOT"])
        / "data"
        / "plugin_data"
        / "astrbot_plugin_stock_market"
        / "groups"
        / f"{namespace}.json"
    )
    print(f"{'OK   ' if data_file.exists() else 'FAIL '}账本落盘: {data_file} ({data_file.stat().st_size if data_file.exists() else 0} bytes)")
    if not data_file.exists():
        failures.append("账本落盘")

    # 退市/复牌：直接改账本标记 ST001 退市，确认行情卡与详情文字都能展示，再走管理员复牌
    saved = json.loads(data_file.read_text(encoding="utf-8"))
    saved["stocks"]["ST001"]["delisted"] = True
    saved["stocks"]["ST001"]["delisted_round"] = int(saved["round"])
    saved["stocks"]["ST001"]["price"] = 30
    saved["stocks"]["ST001"]["prev"] = 30
    data_file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    check("行情(退市)", await call("quote"), "image")
    detail = await call("quote", "ST001")
    check("退市详情", detail)
    if "已退市" not in detail.get("text", ""):
        failures.append("退市详情")
        print("FAIL 退市股票详情应标注已退市")
    try:
        await call("buy", "ST001", "10")
    except Exception as exc:  # noqa: BLE001
        print(f"OK   退市禁买: {exc}")
    else:
        failures.append("退市禁买")
        print("FAIL 退市股票不应还能买入")
    check("复牌", await plugin._cmd_relist(event, namespace, cfg, ["ST001"]))
    print("OK   复牌后详情: " + (await call("quote", "ST001")).get("text", "").splitlines()[0])

    # 第二个群：股票名称全局共享，账本仍然独立
    event_b = FakeEvent(gid="654321", uid="10002", admin=True)
    check("B群开户", await plugin._cmd_open(event_b, "group_654321", cfg, []))
    check("B群行情", await plugin._cmd_quote(event_b, "group_654321", cfg, []), "image")
    b_file = data_file.with_name("group_654321.json")
    b_state = json.loads(b_file.read_text(encoding="utf-8"))
    b_name = b_state["stocks"]["ST001"]["name"]
    b_cash = b_state["accounts"]["10002"]["cash"]
    names_file = data_file.parent.parent / "names.json"
    shared_ok = (
        b_name == "星辰科技"
        and b_cash == cfg.initial_capital
        and names_file.exists()
    )
    print(
        ("OK   " if shared_ok else "FAIL ")
        + f"名称共享/账本独立: B群名称={b_name or '空'} 资金={b_cash} 名称表={names_file.name}"
    )
    if not shared_ok:
        failures.append("名称共享")

    print(f"\n{len(failures)} failure(s)")

    # 真实行情 + 外汇：需要外网；接口不可用时只打印 SKIP，不计入失败
    try:
        real = StockMarketPlugin(  # type: ignore[arg-type]
            None, {"market_admins": ["10001"], "data_source": "real"}
        )
        rcfg = real._cfg()
        ns_real = "group_real"
        ev = FakeEvent(gid="888888", uid="20001")
        await real._cmd_open(ev, ns_real, rcfg, [])
        snap = real.feed.cached()
        if not snap:
            print("SKIP 真实行情：接口无返回，跳过 FX 段")
        else:
            print(f"OK   真实行情帧: {len(snap)} 个品种，状态 {real.feed.status}")
            fxb = await real._cmd_buy(ev, ns_real, rcfg, ["FX_USDCNY", "1000"])
            check("外汇买入", fxb)
            if "FX_USDCNY" not in fxb.get("text", ""):
                failures.append("外汇买入")
            check("汇市", await real._cmd_fx(ev, ns_real, rcfg, []), "image")
            check("外汇走势", await real._cmd_chart(ev, ns_real, rcfg, ["FX_USDCNY"]), "image")
            check("外汇卖单", await real._cmd_limit_sell(ev, ns_real, rcfg, ["FX_USDCNY", "100", "6.9000"]))
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP 真实行情段（{type(exc).__name__}: {exc}）")

    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
