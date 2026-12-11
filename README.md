# 爸爸讲故事 · Dad's Story

用**你自己的声音**给孩子讲故事的 Web 应用。

上传或直接录制一段 10~20 秒的录音，系统会克隆出专属音色，之后所有故事都用这个音色朗读。适合睡前故事、亲子陪伴，也支持多位家长各自录一个音色（爸爸、妈妈、爷爷、奶奶）。

## 功能

- 🎙 **网页内直接录音** — 无需准备音频文件，点一下就能录，自动判断时长
- 📖 **朗读参考文本** — 内置 8 段中国经典故事（孔融让梨、司马光砸缸等），每段约 15 秒，照着念即可
- 🎭 **多音色管理** — 每个账号可创建多个音色并分别命名，随时切换
- 📚 **故事库** — 支持接入任意规模的童话 / 百科语料，分类、搜索、连播
- 📖 **课文朗读** — 可选接入小学语文课文库，按 1~6 年级上下册分组浏览朗读
- 🔤 **内置宋体** — 页面自带裁剪版 Noto Serif CJK SC（2.1MB），安卓/iOS 渲染一致，不依赖系统字体
- 🔖 **继续听** — 列表页顶部自动出现「继续听」卡片，一键回到上次那篇
- 📍 **记住读到哪** — 自动记录段落位置与滚动进度，重新打开时回到原处并提示「已回到上次位置」
- 🔁 **智能缓存** — 相同文本 + 音色的合成结果落盘复用，不重复计费
- 📊 **用量限额** — 每用户每日字符配额，防止额度被单个账号耗尽
- 🛟 **失败回退** — 克隆音色合成失败时自动降级到系统 TTS，保证故事能听

## 技术栈

- **后端**：FastAPI + SQLite，无需额外数据库
- **前端**：原生 HTML/CSS/JS 单文件，无构建步骤
- **语音**：MOSS 音色克隆与 TTS（可替换为其他兼容 OpenAI `/v1/audio/speech` 协议的服务）
- **认证**：scrypt 密码哈希 + itsdangerous 签名 Cookie

## 快速开始

### 1. 准备

```bash
git clone https://github.com/<your-name>/dad-story.git
cd dad-story

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

需要系统安装 `ffmpeg`（用于录音规范化）：

```bash
# Debian / Ubuntu
sudo apt install ffmpeg
```

### 2. 配置

```bash
cp .env.example .env
```

编辑 `.env`，至少填入 `MOSS_API_KEY`：

```env
MOSS_API_KEY=your_moss_api_key_here
```

API Key 申请：https://platform.mosi.cn

### 3. 准备故事数据

程序默认从 `./stories` 读取：

```
stories/
├── storybook/
│   └── story-index.json          # 全量索引（标题、分类、字数、分片号）
└── kids-encyclopedia/
    ├── stories_0.json            # 百科正文（分片）
    └── stories_1.json            # 童话正文（分片）
```

仓库自带一份**示例数据**（8 篇童话 + 6 条百科），可直接跑通流程。

**索引格式** `story-index.json`：

```json
{
  "stories": [
    { "t": "标题", "f": 1, "i": 0, "n": 112 }
  ],
  "encyclopedia": [
    { "t": "标题", "c": "天文地理", "i": 0, "n": 78 }
  ]
}
```

- `f` — 正文所在分片编号，对应 `stories_<f>.json`
- `i` — 该分片内的下标
- `n` — 字数（用于估算朗读时长）
- `c` — 分类（仅百科）

**正文格式** `stories_<f>.json`：数组，每项如下

```json
{
  "title": "太阳系",
  "category": "天文地理",
  "content": "太阳系以太阳为中心，八大行星围绕太阳转……"
}
```

> 用别的语料：按上述格式转换后放进 `stories/`，或通过 `DAD_STORY_ROOT` 指向其他目录。

### 4. 启动

```bash
python3 app.py
```

默认监听 `127.0.0.1:6011`，`root_path=/dad-story`。

浏览器打开 `http://127.0.0.1:6011/dad-story/`

> ⚠️ **录音必须用 HTTPS**。浏览器只在安全上下文（`https://` 或 `localhost`）下允许 `getUserMedia`。部署到公网时请配置好 TLS，否则页面会提示改用上传方式。

### 5. 反向代理（可选）

Nginx 示例：

```nginx
location /dad-story/ {
    proxy_pass http://127.0.0.1:6011/dad-story/;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 25m;
}
```

注意 `client_max_body_size` 要大于 `MAX_UPLOAD_MB`（默认 20MB）。

## 配置项

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `MOSS_API_KEY` | — | **必填**，MOSS API 密钥 |
| `MOSS_BASE` | `https://api.mosi.cn` | MOSS 服务地址 |
| `MOSS_MODEL` | `moss-tts-2.0-flash-preview` | TTS 模型 |
| `MOSS_LANGUAGE` | `Chinese` | 合成语言 |
| `DAD_STORY_SECRET` | 自动生成 | 会话签名密钥；多实例部署必须显式指定 |
| `DAD_DAILY_CHAR_CAP` | `120000` | 每用户每日合成字符上限 |
| `DAD_STORY_ROOT` | `./stories` | 故事数据目录 |
| `DAD_DATA_DIR` | `./data` | 数据库与缓存目录 |
| `DAD_ENV_FILE` | — | 额外加载的 env 文件路径 |

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/register` | 注册（用户名 + 密码） |
| `POST` | `/api/login` | 登录，写入签名 Cookie |
| `POST` | `/api/logout` | 退出 |
| `GET` | `/api/me` | 当前用户信息与音色列表 |
| `POST` | `/api/voices` | 上传录音创建音色（multipart：`file`、`name`） |
| `DELETE` | `/api/voices/{id}` | 删除音色 |
| `GET` | `/api/stories` | 列表（`tab`=stories/encyclopedia/textbook、`grade`、`page`、`size`、`q`） |
| `GET` | `/api/story/{key}` | 故事正文（含 `progress`：上次阅读位置） |
| `GET` | `/api/history` | 最近 30 篇阅读记录（含进度） |
| `POST` | `/api/progress` | 保存阅读位置（`key`、`chunk`、`scroll`、`done`） |
| `GET` | `/api/progress/{key}` | 查询单篇进度 |
| `POST` | `/api/tts` | 合成语音（返回 mp3，带缓存） |
| `GET` | `/api/health` | 健康检查 |

## 课文朗读（可选）

第三个 tab「课文朗读」用于接入小学语文课文，按年级浏览。

### 数据格式

`textbook/textbook-index.json`：

```json
{
  "lessons": [
    { "key": "tb1a-0", "t": "课文标题", "g": "一年级上册", "i": 0, "n": 22 }
  ],
  "grades": [
    { "g": "一年级上册", "n": 22 }
  ]
}
```

- `key` — 唯一键，必须以 `tb` 开头
- `g` — 年级册次，显示在列表与筛选条上
- `i` — 在 `lessons.json` 中的下标
- `n` — 字数

`textbook/lessons.json`：

```json
[
  { "key": "tb1a-0", "title": "课文标题", "grade": "一年级上册",
    "content": "第一段。\n\n第二段。" }
]
```

段落之间用 `\n\n` 分隔，前端会自动分块朗读。

### 导入自己的课文

```bash
python3 scripts/import_textbook.py 你的数据.json
```

脚本接受如下格式并自动生成上面两个文件：

```json
[
  { "grade": "一年级上册", "title": "标题", "paragraphs": ["段落1", "段落2"] }
]
```

> ⚠️ **教材正文通常有版权**。本仓库只带 2 条自造示例，不含任何教材原文。请自行确认你有权使用拟导入的内容。

### 关闭课文 tab

不放入 `textbook/` 数据时，该 tab 显示为空列表；若要彻底隐藏，删掉 `static/index.html` 中 `data-tab="textbook"` 的按钮即可。

## 阅读进度

进度采用**双写**策略，本地优先、服务端兜底：

| 存储 | 内容 | 作用 |
|---|---|---|
| `localStorage` | `ds:pos:<story_key>` → `{c, s, d, t}` | 秒开，不等网络；离线可用 |
| `seen` 表 | `chunk` / `scroll` / `done` | 换设备、清缓存后仍能找回 |

- 滚动时**本地立即写**，服务端节流 2.5 秒写一次
- 关闭阅读页、切换故事时强制写入
- 打开故事时服务端进度优先，本地兜底
- 全部念完自动标记 `done`，列表显示「已读完」；读到一半显示「在读」
- 提示条上的「从头开始」会重置该篇进度

## 字体

项目内置 **Noto Serif CJK SC** 的子集（`static/fonts/`），避免不同设备字体不一致：

| 文件 | 大小 | 说明 |
|---|---|---|
| `NotoSerifSC-Regular.woff2` | 1.0 MB | 常规字重 |
| `NotoSerifSC-Bold.woff2` | 1.1 MB | 粗体 |
| `OFL.txt` | 5 KB | SIL Open Font License 1.1 |

- 子集按本项目实际出现的 5,474 个字符裁剪，完整字体约 23MB
- `font-display: swap`，字体未就绪时先用系统字体渲染，不阻塞首屏
- 字体栈：`'DadSerif' → Songti SC → Noto Serif CJK SC → SimSun → serif`

### 替换成自己的字体

```bash
pyftsubset 你的字体.otf \
  --text-file=charset.txt \
  --output-file=static/fonts/NotoSerifSC-Regular.woff2 \
  --flavor=woff2 --layout-features='' --no-hinting --desubroutinize
```

`charset.txt` 放入你希望覆盖的所有字符（每个字符出现一次即可），然后同步修改
`static/index.html` 里的 `@font-face` 和 `font-family`。

> 若课文/故事内容有更新，记得重新生成字符集并裁剪，否则新字会回退到系统字体。

## 安全说明

- 密码使用 **scrypt**（n=16384, r=8, p=1）加盐哈希，不存明文
- 会话 Cookie 为 **HttpOnly + SameSite=Lax**，签名密钥首次启动自动生成到 `data/session.secret`（权限 600）
- 音色按用户隔离，无法跨账号调用他人的 `voice_id`
- 上传录音经 ffmpeg 规范化：单声道 16kHz、限长 28 秒
- 每用户每日字符配额 + 单次文本长度限制，防止额度滥用

> 本仓库**不包含**任何 API Key、数据库或用户数据。所有敏感配置通过环境变量注入。

## 目录结构

```
.
├── app.py                  # 后端（约 550 行）
├── static/
│   ├── index.html          # 前端单文件
│   └── fonts/              # 内嵌宋体子集（OFL 授权）
├── stories/                # 故事数据（自带示例）
├── textbook/               # 课文数据（自带 2 条示例）
├── requirements.txt
├── .env.example
└── .gitignore
```

运行时会在 `data/` 生成：

```
data/
├── dad-story.db            # SQLite：users / voices / usage / seen（含阅读位置）
├── session.secret          # 会话签名密钥
└── cache/                  # 合成音频缓存（按音色 + 文本哈希）
```

## 已知限制

- 注册接口无验证码 / 邮箱验证，公网部署建议自行加邀请码或限流
- 单机 SQLite，不适合高并发多实例（多实例需换 Postgres 并共享缓存）
- 故事库依赖外部语料，仓库只带示例

## License

MIT