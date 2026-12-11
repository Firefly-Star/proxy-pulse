# ProxyPulse

轻量级 Windows 托盘小工具，用于监控上游 SOCKS5 / VPN 节点的**可达性、延迟**与**经过它的实时流量**，并绘制实时曲线。

## 功能特性

- **极简轻量化**：基于 Python 标准库 `tkinter` + `asyncio` + `pystray` + `Pillow`，无需安装浏览器内核或 `matplotlib` 等重型依赖。
- **系统托盘驻留**：支持关闭窗口最小化到托盘，托盘图标颜色实时反映节点状态（绿=正常、黄=高延迟、红=不可达），悬停显示延迟与实时速率。
- **双维度延迟与可达性探测**：
  - TCP 握手延迟（ms）
  - SOCKS5 认证 + 端到端 HTTP 连通性延迟（ms）及可达率统计
- **本地中转代理与实时流量曲线**：
  - 在本地启动支持 **SOCKS5 / HTTP(S)** 的双协议中转端口（默认 `127.0.0.1:10808`），将流量转发至上游带鉴权的 SOCKS5 节点。
  - 精确统计上下行实时速率（`B/s`、`KB/s`、`MB/s`）与累计流量，绘制实时双线曲线。

## 快速开始

```bash
pip install -r requirements.txt
cp config.example.json config.json
# 编辑 config.json 填入你的 SOCKS5 节点信息，或启动后直接在界面输入 ip:port:user:pass
pythonw main.py
```

启动参数：

- `pythonw main.py`：无控制台窗口启动并显示主界面
- `pythonw main.py --minimized`：启动后直接隐藏到系统托盘
