# ENOKIOSK

アプリID: `xyz.enoki.kiosk` ／ パッケージ名・サービス名: `enokiosk`

表示オンリーのKIOSK画面向け、Linuxサーバー負荷モニター。
Python 3.9+ の標準ライブラリのみで動作します（追加インストール不要）。

## インストール（推奨: .deb）

```sh
./build.sh                               # dist/enokiosk.deb を生成
sudo apt install ./dist/enokiosk.deb
```

インストール時に自動で以下が行われます。

- 依存パッケージのインストール: `python3`、`fastfetch`、`nvidia-smi`、`pciutils`
  - fastfetch は Debian 13+ / Ubuntu 25.04+ のリポジトリにあります。
    それ以前の環境では公式 .deb / PPA を先に入れるか、
    `ENOKIOSK_DEPENDS="python3, pciutils" ./build.sh` で依存を外してください
  - `nvidia-smi` は Ubuntu では仮想パッケージ（ドライバに合う `nvidia-utils-*` が入ります）、
    Debian では non-free の実パッケージです
- 専用システムユーザー `enokiosk` の作成（video / render グループにも追加）
- `enokiosk.service` の登録・有効化（システム起動時に自動起動）・即時起動

設定は `/etc/enokiosk/config.json`（アップグレード時も保持されます）。
ログは `journalctl -u enokiosk -f`、アンインストールは `sudo apt remove enokiosk`
（設定とユーザーまで消す場合は `sudo apt purge enokiosk`）。

## サービスとして手動インストール（.debなし）

```sh
sudo ./packaging/install-service.sh --with-deps   # 依存も apt で入れる
sudo ./packaging/install-service.sh               # サービス登録のみ
sudo ./packaging/install-service.sh --uninstall
./packaging/install-service.sh --dry-run          # 実行内容の確認のみ
```

`/usr/lib/enokiosk` に配置し、既存の `/etc/enokiosk/config.json` は保持します。

## そのまま起動

```sh
./run.sh            # または python3 app.py
```

ブラウザで `http://localhost:6000` を開くだけです。
KIOSK表示例（Chromium）:

```sh
chromium --kiosk --noerrdialogs --disable-infobars http://localhost:6000
```

## 表示内容（1画面）

- **大きく表示**: CPU使用率 / メモリ使用率 / ストレージ使用率 / GPU使用率
  （ストレージとGPUが複数ある場合は5秒ごとに表示デバイスを切り替え、グラフもそのデバイスのものになります）
  - それぞれ過去5分のグラフ付き
- **詳細**: CPU名・コア数・周波数・load、コア別使用率、メモリ容量・空き・キャッシュ・swap、
  全ストレージの使用率、GPU名・VRAM使用量/使用率・温度・消費電力・クロック
- **ネットワーク**: DOWN / UP 速度（Mbps、過去5分グラフ）、インターフェース名・リンク速度・累計転送量
- **CPU温度**: 右上にリング表示（センサー一覧はAPIの `temperatures` で取得可能）
- GPUは右下に使用率とVRAM使用率を同時表示。CPUコア別はタスクマネージャー風に
  コア数で自動分割したグリッドで、コア毎に過去5分グラフを表示
- ホスト名・稼働時間・現在時刻。接続が切れると自動で再接続表示になります
- HD (1280×720) 〜 4K (3840×2160) で全体が比例拡大し、狭い画面では
  優先度の低い要素（グラフ・温度の末尾など）から自動で隠れます
- マウスカーソル非表示・操作不要。GPUや温度センサーが無い機種ではそのカード自体が消えます

## 設定（config.json）

| キー | 既定値 | 説明 |
|---|---|---|
| `host` | `"127.0.0.1"` | 待受アドレス。LANから見たい場合は `"0.0.0.0"` |
| `port` | `6000` | ポート番号 |
| `cors_origins` | `["*"]` | CORS許可オリジン。制限する場合は `["https://example.com"]` のように列挙 |
| `refresh_ms` | `1000` | 更新間隔（ミリ秒） |
| `history_seconds` | `300` | グラフの保持期間（秒） |
| `title` | `"ENOKIOSK"` | 画面タイトル |
| `storage_mounts` | `[]` | 表示するマウントを限定（例 `["/", "/data"]`）。空なら自動検出 |
| `network_interfaces` | `[]` | 対象NICを限定（例 `["eth0"]`）。空なら lo 以外すべて |
| `show` | 全部 `true` | `gpu` / `temperatures` / `cores` などの表示ON/OFF |

環境変数 `KIOSK_HOST` / `KIOSK_PORT` / `KIOSK_CORS`（カンマ区切り）と
CLI引数 `--host` / `--port` / `--config` でも上書きできます。

> ⚠️ 既定は localhost のみ待受です。`host` を `0.0.0.0` にすると
> LAN内の誰でも負荷情報を見られるようになります（読み取り専用・操作APIはありません）。

## API（CORS許可済み）

- `GET /api` … ブラウザで開くとAPIページ（現在値を1秒ごとに自動更新表示）。
  curl / fetch などブラウザ以外からは現在値JSONを返します
- `GET /api/stats` … 現在値一式（JSON）。`/api/current` `/api.json` も同じ
- `GET /api/history` … 過去5分の時系列（CPU/メモリ/ストレージ/GPU/ネットワーク）
- `GET /healthz` … 死活確認

他サイトのダッシュボードから `fetch("http://localhost:6000/api/stats")` のように埋め込めます。

## GPU / 温度の取得方法

- fastfetch: インストール済みなら自動で利用します（`fastfetch.jsonc` の設定で
  60秒ごとに取得）。OS・カーネル・機種名の表示、CPU名・物理コア数・CPU温度、
  GPU名・温度・使用率・VRAMの補完に使います。無くても動作します
- NVIDIA: `nvidia-smi` があれば使用率・VRAM・温度・電力（上限付き）・クロック・
  ファン回転率・メモリ使用率・ドライババージョンを取得
- AMD: `rocm-smi` があればそれを、無ければ DRM sysfs
  （`gpu_busy_percent` / `mem_info_vram_*`）から取得
- Intel等: DRM sysfs + `lspci` の名称（使用率は取れない機種ではVRAM%や温度のみ）
- 温度: `/sys/class/hwmon`、無ければ `/sys/class/thermal`（Raspberry Pi等）
- CPU/メモリ/ストレージ/ネットワーク: `/proc` と `/sys` のみで取得

## Apache リバースプロキシ（kiosk.enoki.xyz）

ENOKIOSK自体は `127.0.0.1:6000` のまま、Apache経由でHTTPS公開する設定例が
`packaging/apache2/kiosk-enoki-xyz.conf` にあります（HTTP→HTTPSリダイレクト、
Let's Encrypt証明書、`/api` もそのまま中継）。

```sh
sudo cp packaging/apache2/kiosk-enoki-xyz.conf /etc/apache2/sites-available/
sudo a2enmod proxy proxy_http headers rewrite ssl
sudo a2ensite kiosk-enoki-xyz
sudo apache2ctl configtest && sudo systemctl reload apache2
```
