---
title: 使用DJI cellular替代无忧行托管sim卡
date: 2026-12-08 20:00:00
categories: tech
toc: true
---

移动的无忧行大概率因为电诈滥用被无限期暂停了。它能托管移动号码，在 App 里收短信、接电话，出境的时候超好用。这一停，海外版 iPhone 只有一个实体卡槽（还得留给流量卡），单卡用户就无辜受伤了。

靠 DJI cellular 模块 + 家里的小主机 + Cloudflare Tunnel + 随行号，跑起了一个还算满足我需求的服务。现在 iPhone 在外面也能接家里这个号的电话和短信，还能外呼、发短信，这两样无忧行都做不到。

部署脚本和完整步骤都放在了 [yvonshong/suixinghao](https://github.com/yvonshong/suixinghao)。随行号原版只支持 Unraid，我在它的基础上主要做了两件事：

1. **移植到 Windows 的 WSL2 + Docker Desktop**：用 usbipd 把模块直通进 WSL2，开机自动挂载，所有服务容器化，家里一台普通 Windows 小主机就能跑，不用单独装 NAS 系统。详见[整体结构](#整体结构)。
2. **在家自动走局域网，不绕 Cloudflare Tunnel**：软路由本地 DNS + 小主机上的 HTTPS 反代，同一个域名在家直连小主机，出门走 Tunnel，App 不用切任何配置。详见[内外网访问](#内外网访问)。

<!-- more -->

## 为什么是这套方案

需求其实很简单：国内号码的卡放在家里，人在外面也能用这个号打电话、收验证码。

市面上的思路大概几种：

- **运营商自己的托管**（无忧行这类）：最省心，但说停就停。
- **双卡手机 / 副机 + 转发**：短信转发好做，电话就只能呼叫转移，外呼不了，呼转在国外还要算漫游费。
- **4G 模块 + SIP**：把模块变成一个 SIP 网关，手机上用 SIP 客户端。功能最完整，但 SIP/RTP 走 UDP，Cloudflare Tunnel 不支持；要从外面连回家只能开端口或者一直挂着 Tailscale 组网，我都不太想。
- **4G 模块 + 随行号**：[随行号](https://github.com/callmepopo/Suixinghao)的服务端把模块的语音、短信包装成 HTTPS / WebSocket 接口，iOS App 走 CallKit，锁屏来电和系统电话一样。走的是 HTTP，正好能套 Cloudflare Tunnel，不需要公网 IP。

最后选了最后一种。

## 硬件：DJI cellular 一代

DJI 一代 4G 模块（型号 QDC507，USB 里显示为 DJI Baiwang）本来是给无人机图传用的蜂窝模块，解锁后在系统里识别为移远 EC25，可以当普通 4G 模块用：

- 有 AT 口，能收发短信、打电话；
- 解锁之后有 root ADB，能打开 UAC 声卡，通话音频可以直接从 USB 走；
- 支持 VoLTE（实测联通卡可用）。

出厂状态下 ADB 和声卡是关着的，USB 身份是 `2ca3:4006`。按 [CellBridge](https://github.com/mccding/CellBridge) 的流程，用 `AT+QADBKEY?` 拿到挑战值，按公开算法算出解锁密码，再改 `usbcfg` 打开 ADB 和 UAC，模块会变成 `2c7c:0125`（Quectel EC25）。这一步会持久改动模块配置，脚本里会先备份原值，可以写回去。

## 整体结构

家里的小主机是一台 Windows，所以没走随行号原版的 Unraid，而是改成了 WSL2 + Docker Desktop：

```text
iPhone「随行号」App
   │  HTTPS / WebSocket（https://voice.你的域名）
   ▼
Cloudflare 边缘 ──(Tunnel, QUIC)──┐
                                   ▼
Windows 小主机
 ├─ usbipd-win：把 USB 模块直通给 WSL2
 └─ WSL2 + Docker Desktop（容器都用 host 网络）
     ├─ hideck              模块发现、短信、统一 AT 队列
     ├─ suixinghao-voice    随行号服务端：电话、音频、App Key、推送
     ├─ suixinghao-sms-guard  守护：防飞行模式 / 短信存储写满，验证码转发
     └─ suixinghao-tunnel   cloudflared
                │ USB（AT 口 + UAC 声卡 + ADB）
                ▼
       DJI QDC507 + SIM 卡（开通 VoLTE）
```

几个组件的分工：

| 组件 | 作用 |
|---|---|
| [usbipd-win](https://github.com/dorssel/usbipd-win) | 把 USB 模块直通进 WSL2，WSL 自带内核已经有 `option`、`snd-usb-audio`，不用编内核 |
| [HiDeck](https://github.com/yibaiba/hideck) | 管模块：发现设备、收发短信、把所有 AT 命令排成一个队列 |
| [MaVo](https://github.com/moluncn/mavo) | 模块侧的语音驱动，通过 ADB 推进模块里加载 |
| [随行号服务端](https://github.com/callmepopo/Suixinghao) | voice-web，负责电话、音频流、App Key、推送 |
| sms-guard | 自己写的小守护脚本，后面细说 |
| cloudflared | 把 `voice.你的域名` 转到本机 `127.0.0.1:7581` |

锁屏推送用的是随行号作者的官方中继，不需要自己的 Apple 开发者账号，也不用 VPS。

## 部署流程概要

详细命令都在仓库 README 里，这里只列步骤：

1. **直通模块**：`usbipd bind` + `usbipd attach --wsl --auto-attach`。仓库里有个 Windows 计划任务脚本，登录后自动挂载，模块重启也能自动挂回去。
2. **只读探测**：`scripts/probe.sh` 只发查询命令，确认型号、SIM、信号、VoLTE 状态。
3. **开 ADB + 声卡**：`scripts/enable-adb-uac.sh`，之后要重新 `usbipd bind` 新的 USB 设备。
4. **编译服务端**：在 Docker 里用 Go 编译 voice-web，WSL 里不用装 Go。
5. **下载驱动**：MaVo 的 release 包里取出两个内核模块和一个 PCM bridge，对照校验清单。
6. **起服务**：先起 HiDeck 添加设备，再起 voice 和 sms-guard。
7. **Cloudflare Tunnel**：Zero Trust 后台建 tunnel，Published application 指向 `http://127.0.0.1:7581`，本地用 token 起 cloudflared。
8. **App**：网页上签发 App Key，App 里填服务地址和 Key，再申请锁屏推送。

随行号 App 在 App Store 上架，但不含国区，需要切一个美区或港区的 Apple ID 下载。

## 内外网访问

在外面的时候，App 走 `https://voice.你的域名`，经 Cloudflare Tunnel 回家。

在家的时候再绕一圈 Cloudflare 就很蠢了。域名本来就托管在 Cloudflare，公网上 `voice.你的域名` 解析到 Tunnel；我在家里软路由上再加一条本地 DNS，把同一个域名解析到小主机的局域网地址。

光改解析还不够：服务端只在 `127.0.0.1:7581` 上监听 http，App 用的却是 `https://`。所以小主机上又跑了 Caddy / nginx 做反向代理，在局域网里接住 443 的 HTTPS 请求，转给本机的 7581。

证书用 Let's Encrypt 的 DNS 验证（DNS-01）签发：给反代一个只有该域名 DNS 编辑权限的 Cloudflare API Token，签发和续期时它自己去 Cloudflare 加一条 TXT 记录完成验证。这样小主机不用对公网开 80 / 443 端口，也能拿到正规证书，App 在家和在外看到的是同一个域名、同样受信任的证书。

```text
在外：App ─► Cloudflare ─► Tunnel(cloudflared) ─► 127.0.0.1:7581
在家：App ─► 软路由 DNS ─► 小主机反代(443) ─► 127.0.0.1:7581
```

这样 App 不用改任何配置：在家自动走局域网，出门自动走 Tunnel。


## 验证码自动填充

用了一阵发现一个体验问题：iOS 键盘上方的「来自信息」验证码填充只认系统「信息」App，第三方 App 收到的短信没法自动填。这个要靠app开发者来实现了。

但 iOS 17 起系统也会从「邮件」App 里识别验证码。所以让 sms-guard 顺便做了个转发：每 5 秒查一次新短信，含验证码的就用 iCloud 的 App 专用密码发一封邮件给自己。iCloud 邮件是推送的，几秒就到，键盘上方会显示「来自邮件」，再打开「使用后删除」，邮箱也不会堆满验证码。

Gmail 在 iOS 邮件里不推送，Outlook 个人账号又停用了密码 SMTP，所以只推荐 iCloud。

## 用下来

- 来电是 CallKit，锁屏和系统电话一样弹出来，接听双向有声。
- 能外呼、能发短信，这点比无忧行还强。
- 一个号一个模块，家里需要一台常开的机器，模块和小主机重启后能自动恢复。
- 隐私上，短信、通话都只在自己的机器上，只有推送经过随行号的中继。

需要注意的是 HiDeck 是 PolyForm Noncommercial 许可，禁止商用；MaVo 的内核模块是 GPL-2.0。我的仓库只是部署适配，不包含它们的源码和二进制，要自己按 README 去原项目获取。

## 致谢

- [callmepopo/Suixinghao](https://github.com/callmepopo/Suixinghao)：服务端、网页、iOS App
- [mccding/CellBridge](https://github.com/mccding/CellBridge)：QDC507 开 ADB / UAC 的流程
- [yibaiba/hideck](https://github.com/yibaiba/hideck)：模块管理和短信
- [moluncn/mavo](https://github.com/moluncn/mavo)：模块语音驱动
- [iniwex5/dji-voice-go](https://github.com/iniwex5/dji-voice-go)：QADBKEY 算法参考
