# UniFi Fan Monitor（Home Assistant 集成）

[![Validate](https://github.com/JoeFu/ha-unifi-fan-monitor/actions/workflows/validate.yml/badge.svg)](https://github.com/JoeFu/ha-unifi-fan-monitor/actions/workflows/validate.yml)
[![hacs](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/docs/faq/custom_repositories)

[English](README.md)

通过 SSH **只读**监控 UniFi OS 设备（Dream Wall、UDM-Pro、UDM-SE 等）的温度和风扇转速，在 Home Assistant 里显示成传感器，可以画历史曲线、做自动化告警。

**它不会改任何风扇设置。** 集成里没有任何写入代码，风扇仍由 UniFi OS 自带的 `ufcd` 控制。

## 能看到什么

在 UniFi Dream Wall 上的实际效果：

| 实体 | 来源 | 示例 |
|---|---|---|
| CPU temperature | `ubnt-systool cputemp` | 64.2 °C |
| Board temperature 1 / 2 / 3 | `/sys/class/hwmon/hwmon0/device/temp*_input` | 64.3 / 67.3 / 62.0 °C |
| Fan 1 speed / Fan 2 speed | `fan*_input` | 1606 / 2523 rpm |
| Fan 1 PWM / Fan 2 PWM | `pwm*`（换算成 %，属性里有原始 0–255 值） | 37.6 % |
| PSU 1 temperature | `hwmon` 名为 `g1320_psu1` 的芯片 | 44.8 °C |
| Disk sda temperature | `smartctl -n standby -A /dev/sda` | 60 °C |
| Stock fan daemon (ufcd) | `systemctl is-active ufcd` | 运行中 |

- 传感器是**自动发现**的：读到什么就建什么，换别的 UniFi OS 型号一般也能用。
- 添加时转速为 0 的风扇（例如没接风扇的 fan3、fan4）和读数低于 10 °C 的温度（例如 Dream Wall 上没用到的 `g1320_psu0`，读数 3.6 °C）**默认禁用**，需要的话可以在实体设置里手动启用。
- 硬盘温度默认 5 分钟读一次。`smartctl` 带 `-n standby` 参数，休眠中的硬盘会被跳过，不会被唤醒。

## 安装（HACS）

1. HACS → 右上角 ⋮ → **Custom repositories**（自定义存储库）
2. Repository 填 `https://github.com/JoeFu/ha-unifi-fan-monitor`，Type（类型）选 **Integration**，点 Add
3. 在 HACS 里搜索 **UniFi Fan Monitor** → Download（下载）
4. 重启 Home Assistant
5. 设置 → 设备与服务 → 添加集成 → 搜索 **UniFi Fan Monitor**

手动安装：把 `custom_components/unifi_fan_monitor` 复制到 HA 配置目录的 `custom_components/` 下，然后重启。

## 设置

1. 在 UniFi OS 网页 → 控制台设置里开启 **SSH** 并设置密码。用户名固定是 `root`。
2. 添加集成时填写设备地址（例如 `192.168.1.1`）、端口 22、用户名 `root` 和密码。
3. 下一步会显示设备的 **SSH 主机密钥指纹**（`SHA256:...`）。把它和你自己第一次 `ssh root@设备地址` 时看到的 `ED25519 key fingerprint is SHA256:...` 对比，**一致才提交**。

提交后，这个密钥会被固定下来。以后如果设备的密钥变了（恢复出厂设置、某些固件升级，或者有人在拦截连接），集成会拒绝连接，并在 HA 里提示你重新验证、核对新指纹。

**密码只会在你确认指纹之后才发送。** 读取指纹这一步不登录。

### 选项

设置 → 设备与服务 → UniFi Fan Monitor → 配置：

- 温度和风扇轮询间隔：默认 30 秒，范围 10–3600 秒
- 硬盘 SMART 轮询间隔：默认 300 秒，范围 60–86400 秒

## 安全说明

- 集成在设备上只执行两个固定脚本（见 [`remote.py`](custom_components/unifi_fan_monitor/remote.py)），只做以下读取操作：
  - 读 `/sys/class/hwmon` 下的文件
  - `ubnt-systool cputemp`
  - `systemctl cat` 和 `systemctl is-active ufcd.service`
  - `hostname`
  - `/etc/board.info` 和 `/usr/lib/version`（存在时）
  - `smartctl -n standby -A`
- 没有任何写入 `/sys`、停止服务或修改配置的代码。
- UniFi OS 只提供 `root` SSH 账号，所以集成以 root 登录。密码保存在 HA 的配置存储里（`.storage/core.config_entries`），和其他集成的密码一样。
- 不读取 `~/.ssh` 里的密钥、不使用 ssh-agent、不读取 `~/.ssh/config`。
- 诊断信息（设备页 → 下载诊断）会隐去地址、用户名、密码和主机名。

## 已知限制

- 实体在添加集成时根据当时读到的数据创建。之后插了新硬盘或换了设备，要重新加载集成才会出现新实体。
- 板载三个温度传感器分别对应哪个部件，UniFi 没有公开，所以只叫 Board temperature 1/2/3。
- 设备型号和固件版本从 `/etc/board.info`、`/usr/lib/version` 读取，读不到时显示为 “UniFi OS console”。
- 集成图标需要 Home Assistant 2026.3 或更新版本才会显示；旧版本照常可用，只是没有图标。
- UniFi 交换机（USW）的风扇由固件控制，系统里没有 hwmon 接口，不支持。

## 开发

```bash
pip install -r requirements_test.txt
python -m pytest -v
```

测试会：
- 用模拟 Dream Wall 的 sysfs 目录树，实际运行上面那两个 shell 脚本；
- 对一个本地 asyncssh 服务器测试主机密钥固定、密码登录和断线重连；
- 用 Home Assistant 测试框架跑配置流程和实体创建。

## 致谢

参考了 [iMike78/udm_pwm](https://github.com/iMike78/udm_pwm) 和 [iceteaSA/unifi-fan-control](https://github.com/iceteaSA/unifi-fan-control) 对 UniFi 风扇接口的整理。本项目代码为独立编写。

图标是 [home-assistant/brands](https://github.com/home-assistant/brands/tree/master/core_brands/ubiquiti) 里的 Ubiquiti 品牌图标。Ubiquiti、UniFi 和 U 标志是 Ubiquiti Inc. 的商标。**本项目与 Ubiquiti 无关，也未获其认可。**

## 许可证

[MIT](LICENSE)
