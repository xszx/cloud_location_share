# vivo 云服务 · 查找设备 本地复刻

Python(Flask) 后端 + 单页前端。前端所有请求都打到本地 `127.0.0.1:8099`，
由后端转成官方 Web 端接口（`webcloud.vivo.com.cn` + `find.vivo.com.cn`）。

两种运行模式：

| 模式 | 用途 | 数据来源 |
| --- | --- | --- |
| **真实模式**（默认） | 操作自己 vivo 账号下的真机 | 官方接口 |
| **演示模式** `--demo` | 没账号也能点、能看地图、能改机型 | `app/data/mock_devices.json` |

---

## 1. 怎么启动

### 1.1 一次性准备

```powershell
# 安装依赖（Python 3.10+，本机是 3.12）
py -3 -m pip install -r requirements.txt

# 浏览器登录兜底方案需要本机 Chrome（Playwright 直接调 channel="chrome"）
# 如果没装 Chrome，改成 playwright install chromium
```

> 本机 `python` 指向 ArcGIS 的 Python 2.7，请用 `py -3`。
> 也可以用绝对路径 `C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe`。

**二维码（可选）**：`分享位置` → PC 弹窗里的二维码需要 `qrcode` 包。

```powershell
py -3 -m pip install qrcode
```

没装也能用——弹窗里会提示「二维码不可用」，下面的共享页 / 高德链接照样能复制。

### 1.2 启动（推荐：双击 bat）

- `start.bat` —— 真实模式
- `start_demo.bat` —— 演示模式

### 1.3 启动（命令行）

```powershell
cd "D:\反编译\改写vivo云服务\app"

py -3 app.py                 # 真实模式，默认入口 http://127.0.0.1:8099/
py -3 app.py --demo          # 演示模式（本地假数据）
py -3 app.py --demo --port 9000   # 换端口
```

等价于 `--demo` 的环境变量写法：

```powershell
$env:VIVO_MOCK=1; py -3 app.py
```

启动成功后终端会打印：
```
==============================================================
模式：真实 —— 需要先登录 vivo 账号（页面右上角「登录」）
入口：http://127.0.0.1:8099/
入口密码：默认 FindPhone@2026
==============================================================
```

演示模式还会列出读到的设备清单，方便确认 json 是否生效。

首页现在通过密码入口进入 `/console`。默认入口密码为 `FindPhone@2026`，可在启动前通过
环境变量 `VIVO_ENTRY_PASSWORD` 修改；例如 PowerShell：

```powershell
$env:VIVO_ENTRY_PASSWORD='your-password'; py -3 app.py
```

### 1.4 停止 / 重启

```powershell
Get-Process python | Stop-Process -Force   # 注意会杀掉所有 python 进程
```

端口被占用时也可以在命令里换端口：`py -3 app.py --port 9001`。

### 1.5 登录（只有真实模式需要）

浏览器打开页面 → 右上角「登录」，三种方式：

1. **账号密码** —— 走 `passport.vivo.com.cn`，AES+RSA 加密已复现；命中风控返回 `10110` 时页面内嵌顶象滑块，拖动通过后自动重试。
2. **短信验证码** —— 先发码再登录，同样支持滑块。
3. **浏览器登录**（最稳）—— 用本机 Chrome 打开官方授权页，手动登录后脚本自动导出 Cookie。

也可以「粘贴 Cookie」：从已登录 `find.vivo.com.cn` 的浏览器里复制整段 Cookie，必须含
`vivo_yun_csrftoken` 和 `vivo_account_cookie_iqoo_vivotoken`。

Cookie 存在 `app/data/session.json`，重启服务不会丢；「清除会话」按钮会清空它。

---

## 2. 怎么设置模拟的机型 / IMEI

### 2.1 关键结论

真实模式下的设备列表**来自你 vivo 账号的云端数据**，`emmcId / imei / model / deviceType`
由服务端返回，不能靠改本机配置伪造——服务端按设备 ID 下发指令，随便编一个 IMEI 只会
拿到「设备不存在」。

所以「自定义机型、IMEI」只在**演示模式**里成立：`app/data/mock_devices.json` 就是那份
假设备库，服务每次启动读一遍，改文件后**刷新页面**即可（后端按文件修改时间自动重载，
不用重启）。

### 2.2 文件位置

```
app/data/mock_devices.json
```

第一次以 `--demo` 启动时如果不存在会自动生成一份带手机 / 手表 / 家庭共享三台设备的示例。

### 2.3 手机设备字段

```json
{
  "requireAuth": false,
  "devices": [
    {
      "emmcId": "EMMC-DEMO-0001",
      "imei": "860000000000001",
      "model": "vivo X100 Pro",
      "deviceName": "我的 X100 Pro",
      "deviceType": 1,
      "version": "3",
      "online": 1,
      "battery": 76,
      "charging": 1,
      "wifi": "HomeWiFi",
      "lostModeStatus": 0,
      "ringStatus": 0,
      "location": {
        "longitude": 116.397128,
        "latitude": 39.916527,
        "locationDesc": "北京市东城区东长安街"
      }
    }
  ]
}
```

| 字段 | 含义 | 注意 |
| --- | --- | --- |
| `emmcId` | 设备主键（eMMC ID） | **必填且唯一**，前端选设备、发指令都靠它 |
| `imei` | 设备 IMEI | 手机建议填；双卡设备官方只给一个主 IMEI |
| `model` | 机型代号 | 列表里第二行显示的就是它（如 `vivo X100 Pro`、`PD2309`） |
| `deviceName` | 用户自定义设备名 | 列表主标题；不填会退回 `model` |
| `deviceType` | 设备类型 | `1` = 手机；`3/4/6/7` = 穿戴（手表/耳机）；见 2.5 |
| `version` | 设备协议版本 | 手机一般 `"3"`；穿戴后端强制 `4` |
| `online` | 在线状态 | `1` 在线 / `2` 离线待唤醒 / `0` 离线 |
| `battery` / `charging` | 电量 / 是否充电 | `charging: 1` 显示「· 充电中」 |
| `wifi` | 连接的 WiFi 名 | 显示在「信号」一行 |
| `lostModeStatus` | 丢失模式 | `0` 正常 / `1` 已开启 |
| `location` | 最后位置 | 经纬度是 **BD09（百度坐标）**，前端会自己转 GCJ02 给高德底图 |
| `locationDesc` | 地址文字 | 显示在列表和「地址」一行 |
| `track` | 轨迹点数组（可选） | 不填就按 `location` 自动生成 3 个点 |
| `history` | 历史位置（可选） | 不填自动生成 2 条 |

`locationDesc` 建议直接写中文地址——逆地理编码用的百度 ak 已失效，前端不会自己解析。

### 2.4 常见改法

**加一台手机**：往 `devices` 里再 push 一个对象，`emmcId` 换个没重复的值。

**改机型**：只改 `model` 和 `deviceName` 即可，其余字段照抄。

**改 GPS 位置**：改 `location.longitude/latitude`。想验证坐标换算就看落点是否在高德底图对应街区
（页面右上角下拉框可切「原始（百度坐标）」对比偏移）。

**改成「数据清除中」**：加 `"clearStatus": 1`，手机的「撤销清除」按钮才有意义。

**打开二次验证**：把顶层 `"requireAuth": true`。此时关机 / 锁定 / 备份 / 清除 / 关闭丢失 /
撤销清除 会先返回 `403`，前端弹「安全验证」框；提交任意密码后重放同一动作并带上
`sequenceNo`，与官方 `menuOperate` 的链路一致。

### 2.5 演示穿戴设备（手表 / 耳机）

```json
{
  "emmcId": "EMMC-DEMO-WATCH",
  "imei": "",
  "iotMac": "AA:BB:CC:DD:EE:FF",
  "model": "vivo WATCH 3",
  "deviceName": "我的手表",
  "deviceType": 3,
  "version": "4",
  "online": 0,
  "battery": 54,
  "charging": 0,
  "location": { "longitude": 116.407526, "latitude": 39.90403, "locationDesc": "北京市东城区东华门街道" }
}
```

后端判定顺序（`VivoFind.kind`）：

1. 有 `memberOpenid` → 家庭共享（`/findphone/family/*`）
2. 有 `iotMac` → 穿戴（`/findphone/iot/*`）
3. `deviceType ∈ {3,4,6,7}` 且**没有** `emmcId` → 穿戴
4. 其余 → 手机

所以手表/耳机务必带 `iotMac`（或去掉 `emmcId`），否则会被当成手机，前端就会多出
锁定/备份/清除/关机这些官方没有为穿戴提供的按钮。

耳机（TWS）是「一只耳塞」还是「整盒」由两个可选字段决定：

```json
"_ear": { "parentMac": "PARENT:MAC", "earSide": 1 },
"_earSide": 1
```

- 带 `_earSide: 1` → 只操作选中的那只耳塞（拼 `parentMac + earSide`）
- 只有 `_ear` 不带 `_earSide` → 操作整盒（拼 `caseStatus`）

### 2.6 家庭共享设备

```json
{
  "emmcId": "EMMC-DEMO-FAMILY",
  "imei": "860000000000009",
  "model": "vivo S19",
  "deviceName": "妈妈的手机",
  "deviceType": 1,
  "online": 1,
  "memberOpenid": "MOCK-OPENID-MOM",
  "location": { "longitude": 121.473701, "latitude": 31.230416, "locationDesc": "上海市黄浦区人民广场" }
}
```

带 `memberOpenid` 就自动进家庭分组，前端显示「家庭」徽标，并隐藏关机 / 撤销清除 / 移除
（官方没有这几条 family 接口）。

### 2.7 家庭成员（位置共享）

「家庭成员」标签页走 `/share/web/*`（加密通道，见 `docs/接口对照.md` 第 15 章），
演示数据在同一个文件的 `familyMembers` 里：

```json
{
  "openid": "MOCK-OPENID-MOM",
  "nickname": "妈妈",
  "remark": "妈妈",
  "relationship": 1,
  "sharedBy": 2,
  "onlineStatus": 2,
  "supportGeofence": 1,
  "hasIdentifyDevice": 1,
  "accountRole": 1,
  "location": { "longitude": 121.473701, "latitude": 31.230416, "locationDesc": "上海市黄浦区人民广场" },
  "events": [
    { "id": "EV-1", "action": "到达", "poi": "上海市黄浦区人民广场",
      "geofenceRadius": 500, "ctime": "2026-11-29 09:12:00", "remark": "到公司", "nickName": "妈妈" }
  ]
}
```

| 字段 | 含义 | 注意 |
| --- | --- | --- |
| `openid` | 成员主键 | 与设备上的 `memberOpenid` 相同就会被关联成「这个人的设备」 |
| `sharedBy` | 共享方向 | `1` 我共享给对方、`2` 对方共享给我、`9` 已把我移出 |
| `onlineStatus` | 在线态 | `2` 在线；其它走「对方设备未联网或已关机…」文案 |
| `accountRole` | 成员角色 | `2` 是孩子账号，详情卡会多出「代表孩子位置的设备」按钮 |
| `childDevices` | 孩子账号下的设备 | 只有 `accountRole: 2` 才用；`asBindDevice: true` 是当前选中的那台 |
| `events` | 位置提醒记录 | 字段名照抄官方 `PositionHistory`（`action` / `geofenceRadius` / `nickName`） |

`location.time` 不填且**有经纬度**时，会自动补一个「20 分钟前」，方便看离线时间文案；
没有经纬度就不要编时间（服务端只在真有位置时才下发 `lastLocation.ctime`）。

### 2.8 界面怎么用

左侧顶部两个标签，**地图下方的信息卡片跟着标签页切换**：

| 标签 | 下方卡片 | 说明 |
| --- | --- | --- |
| **设备** | 定位状态 / 远程指令 / 上线提醒 / 历史位置 | 只显示设备相关卡片，「请求日志」常驻 |
| **家庭成员** | 家庭成员 | 只显示成员信息卡，不再混着设备卡片 |

「设备」标签页点设备卡片 → 右侧显示状态、指令按钮、历史、提醒；「定位状态」卡
底部还有一个「分享位置」按钮（把当前设备的最后位置做成二维码/高德链接）。

「家庭成员」标签页点成员 → 地图打点 + 五个动作按钮：

- **查看位置** —— 重新按成员 `lastLocation` 打点（BD09→GCJ02）；
- **轨迹** —— `POST /findphone/family/positionTrack`，孩子账号用「代表孩子位置」那台设备；
- **位置提醒记录** —— `GET /api/family/member`（内部走 `/share/web/geofence/queryEventList`），
  按官方文案渲染成「<昵称> 已<到达/离开> “备注”」；
- **分享位置** —— 见 2.9；
- **移除共享** —— `POST /share/web/contact/removeShare`，会先弹确认框（破坏性操作）。

成员卡片标题右边的「刷新位置」按钮只刷新**当前选中**的这位成员：实时重打一次成员详情
（`querySingleContacts` + `queryChildDevices`），更新卡片、左侧列表和地图落点，
再给一个 toast；不会顺带刷新整份成员列表。

点成员时前端还会静默拉一次成员详情，把 `lastLocation` / 在线态 / 孩子设备刷成服务端最新值。

设备/成员都没有位置时不会把 marker 乱挪，只在顶部 toast 说明原因（如「对方未与您共享位置」）。

### 2.9 分享位置 + 精简共享页

给家人看「某个人 / 某台设备现在在哪」，只读、不用登录：

| 页面 | 地址 | 用途 |
| --- | --- | --- |
| 查找设备首页 | `/console` | 先在根路径输入入口密码 |
| 精简共享页 | `/share.html?source=<来源>&id=<目标>` | 指定目标 → 看位置 → 刷新 → 跳高德 App |
| 二维码 | `GET /api/share/qr?data=<url>` | 返回 SVG 二维码（PC 弹窗里用） |

点「分享位置」时的行为：

- **手机 UA**（含微信内置浏览器）→ 直接打开高德 App 链接（`uri.amap.com`，`callnative=1`）；
- **PC** → 弹窗出二维码，两个页签：
  - **高德位置**（默认）：二维码内容就是高德链接，手机扫码直接在这个点打开高德；
  - **精简共享页**：二维码指向 `/share.html`，家人打开后能刷新、能跳高德。

从家庭成员卡片生成的精简共享链接只读取该成员的位置，不加载来源和成员列表；页面显示刷新位置、
自动刷新、地图、地址、刷新时间和高德打开。高德先使用 Android intent 协议，15 秒后仍留在当前页
才用高德 HTTP 链接新窗口兜底。后端换算好 GCJ02 再给前端，页面本身不算坐标。

#### 抽象层（以后接小米 / OPPO）

`app/share_link.py` 定义 `LocationSource`，一个来源 = 「一组可分享目标 + 每目标的坐标」：

```python
class LocationSource:
    key = ""            # ?source= 用的标识
    label = ""          # 下拉框里显示的名字
    provider = ""       # 品牌
    coordinate = "bd09" # 原始坐标系：bd09 / gcj02 / wgs84（基类负责换算成 GCJ02）

    def list_targets(self): ...          # -> [{id, name, subtitle, avatar, online, location}]
    def fetch_location(self, target_id): ...  # -> {longitude, latitude, time, locationDesc, ...}
```

已注册两个：

| key | 说明 | 数据来源 |
| --- | --- | --- |
| `vivo-family` | vivo 家人共享（默认） | `/share/web/contact/*`（密文通道） |
| `vivo-device` | 查找设备 | `/findphone/v3/devices` 里缓存的最后位置 |

接新品牌只要写一个子类并 `register()`，`/api/share/sources` 会自动带上它，
精简共享页的来源下拉里立刻可选，**前端一行都不用改**：

```python
# app/share_link.py 末尾
class XiaomiSource(share_link.LocationSource):
    key, label, provider = "xiaomi", "小米云", "xiaomi"
    coordinate = "gcj02"

    def list_targets(self):
        return [{"id": "...", "name": "..."}]

    def fetch_location(self, target_id):
        return {"longitude": ..., "latitude": ..., "time": ..., "locationDesc": "..."}

share_link.register(XiaomiSource())
```

分享相关的接口：

| 接口 | 作用 |
| --- | --- |
| `GET /api/share/sources` | 已注册的来源（key / label / 原始坐标系） |
| `GET /api/share/targets?source=` | 该来源下可分享的目标（人 / 设备） |
| `GET /api/share/location?source=&id=` | 目标当前位置：原始坐标 + `gcj` + 高德链接 + 刷新时间 |
| `GET /api/share/link?source=&id=` | 分享用：`amapUrl` / `shareUrl` / `isMobile` |
| `GET /api/share/qr?data=` | 二维码 SVG（需要 `qrcode` 包，没装就降级成复制链接） |

---

## 3. 目录

```
app/
  app.py          Flask 路由层（48 条 /api/*）
  vivo_find.py    官方接口客户端（设备分类、前缀分叉、指令、二次验证）
  vivo_share.py   家人位置共享客户端（/share/web/* + MaodunCipher）
  share_link.py   定位分享抽象层（LocationSource：vivo-family / vivo-device）
  vivo_passport.py passport 登录（AES-128-CBC + RSA）
  login_browser.py Playwright 有头登录兜底
  mock_api.py     演示模式假数据
  data/session.json       Cookie 快照
  data/mock_devices.json  演示设备库（--demo 才用）
  web/index.html  单页前端（Leaflet + 高德瓦片）
  web/share.html  精简共享页（只读定位，给家人看）
docs/接口对照.md  接口/参数/错误码/坐标系/按钮显隐矩阵
work/             解包产物与离线回归脚本
requirements.txt
start.bat / start_demo.bat
```

## 4. 自检脚本（不联网）

```powershell
cd "D:\反编译\改写vivo云服务"
py -3 work\check_kind_paths.py   # 三类设备的 path+params 是否都在官方接口表内
py -3 work\ui_regress.py         # Playwright + route mock 跑完整 UI 流程
py -3 work\map_check.py          # 地图瓦片/点位/轨迹渲染
py -3 work\demo_check.py         # 演示模式走查（需先 --demo 启动）
py -3 work\demo_auth_check.py    # 演示模式 + 二次验证链路
py -3 work\family_check.py       # 家庭成员（需先 --demo 启动；换端口带参数，如 8100）
py -3 work\family_live_check.py  # 家庭成员（真实模式，需已登录）
py -3 work\share_check.py        # 卡片切换 / 刷新位置 / 分享二维码 / 精简共享页（需 --demo）
py -3 work\share_cipher_check.py # /share/web/* 密文通道（会打真实服务端一次）
```

> `demo_check.py` / `demo_auth_check.py` / `family_check.py` / `share_check.py`
> 都接受一个可选端口参数：`py -3 work\family_check.py 8100`。不传默认 `8099`。
