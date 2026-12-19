"""Isolated Claude Code stdio server. Copied to an empty temporary directory.

No database, project imports, provider credentials, file names or URLs are accepted
from the model. The parent owns query selection, quotas and evidence validation.
"""
import json
import socket
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations


server = MCPServer("Richman")
readonly = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def exchange(action: str, key: str) -> str:
    if len(key) > 40 or not key.isascii():
        return "invalid_key"
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(24)
            client.connect(str(Path(__file__).with_name("public.sock")))
            client.sendall(json.dumps([action, key]).encode() + b"\n")
            result = client.makefile("rb").readline(24576)
            return result.decode().strip() or "unavailable"
    except (OSError, UnicodeError):
        return "unavailable"


@server.tool(annotations=readonly, structured_output=False)
def evidence(topic: str) -> str:
    """查指定公开主题的已核验指标，含单位、时期与引用号。仅可使用清单中的 topic。"""
    return exchange("evidence", topic)


@server.tool(annotations=readonly, structured_output=False)
def previous(topic: str) -> str:
    """取回本研究上次定下的验证指标及当前值，topic 用清单中的 prior 主题。"""
    return exchange("previous", topic)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                                         openWorldHint=True), structured_output=False)
def web_fetch(topic: str) -> str:
    """按公开数据源名称查证，按需更新已到期官网数据。多文件财报只排队。仅传入 fetch 清单中的主题，不能传 URL。"""
    return exchange("web_fetch", topic)


@server.tool(annotations=readonly, structured_output=False)
def trajectory(ref: str) -> str:
    """用可跟踪的 X 编号查询同口径历史、相邻差额和前期范围。按日期倒序，仅读当前会话的公开数据。"""
    return exchange("trajectory", ref)


@server.tool(annotations=readonly, structured_output=False)
def sensitivity(topic: str) -> str:
    """仅限清单中的 pjmBounds 预测缺口上限、pjmPeers 逐周排除、pjmShape 时段拆分、collectionStress 回款延后、ticPace 季度持平门槛。试算不作真实观测。"""
    return exchange("sensitivity", topic)


if "--precedents" in sys.argv:
    @server.tool(annotations=readonly, structured_output=False)
    def precedents(topic: str) -> str:
        """仅限 realYieldSox。查实际利率变化后半导体相对表现的历史分组。只读，不用于预测或跟踪。"""
        return exchange("precedents", topic)


if __name__ == "__main__":
    server.run()
