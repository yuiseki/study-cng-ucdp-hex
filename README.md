# study-cng-ucdp-hex

> **A Cloud Native Geospatial study, sibling of [study-cng-overture-buildings-tile][prev1] and [study-cng-fsq-os-places-tile][prev2]: dynamic H3 hex aggregation server for the UCDP Georeferenced Event Dataset, served as a JSON aggregate (no MVT, no tiles), rendered with deck.gl on top of MapLibre.** The interesting result is the *negative* one: hex aggregation does not belong in MVT.

| | |
| --- | --- |
| **viewer (static)** | https://yuiseki.github.io/study-cng-ucdp-hex/ |
| **function (serverless)** | https://ucdp-hex-cng.yuiseki.com/health |
| **example aggregate** | https://ucdp-hex-cng.yuiseki.com/aggregate?bbox=20,15,60,45&resolution=3 |

## なぜ作ったか

[`study-cng-overture-buildings-tile`][prev1] (Overture / STAC 索引) と [`study-cng-fsq-os-places-tile`][prev2] (Foursquare / Parquet `_metadata` 索引) で、 **GeoParquet を S3 から bbox 部分読みして MVT を動的合成する** という形を 2 種類の dataset でやった。 これらは Cloud Native の data locality + MVT push-down の例として綺麗に成立する。

この study は、 同じ「dynamic vector tile」 のパターンを **hex 集約** に拡張しようとしたら **MVT という配信形式に行き詰まる** ことを実装で示すのが目的。 解決はベクトルタイルの外側にある。

[prev1]: https://github.com/yuiseki/study-cng-overture-buildings-tile
[prev2]: https://github.com/yuiseki/study-cng-fsq-os-places-tile

## できること

- ブラウザでパン・ズームすると、 viewport の bbox に該当する UCDP 紛争イベント (1989-2024 / 全世界 / 463k events) が **動的に H3 hex 集約** されて返る
- ズームに応じて H3 resolution が自動調整 (z=4 で res 2、 z=10 で res 8 等)
- `year_min` / `year_max` / `type_of_violence` (1=state-based / 2=non-state / 3=one-sided) で動的フィルタ
- `indicator` (`event_count` / `total_deaths` / `civilian_deaths`) を viewer 側で切り替え (サーバ再 fetch なし)
- viewer は GitHub Pages、 function は Knative ksvc on z-t

## アーキテクチャ

```
┌─────────────────────────────────────────┐         ┌─────────────────────────────────┐
│ frontend (static)                       │         │ function (dynamic)              │
│ yuiseki.github.io/                      │ ──────► │ ucdp-hex-cng.yuiseki.com        │
│ study-cng-ucdp-hex/                     │         │ (Knative ksvc on z-t)           │
│   docs/index.html                       │         │   FastAPI (uvicorn)             │
│     - MapLibre GL JS  (basemap)         │         │     ↓                           │
│     - deck.gl MapboxOverlay             │         │   DuckDB + h3 community ext     │
│       - H3HexagonLayer (cell rendering) │         │     ↓                           │
│   docs/style.json     (Esri Imagery)    │         │   in-memory `events` table      │
└─────────────────────────────────────────┘         │   (UCDP GED v25.1 CSV, 463k)    │
                                                    └─────────────────────────────────┘
```

### 1 リクエストの流れ

1. ブラウザの map が `moveend` を発火、 viewer が `map.getBounds()` から bbox を計算
2. zoom から H3 resolution を計算 (`z - 2` clamp 1..9)
3. `https://ucdp-hex-cng.yuiseki.com/aggregate?bbox=...&resolution=N&year_min=...&year_max=...&type_of_violence=...` に GET
4. Cloudflare Tunnel が z-t の Knative Kourier 入口に転送
5. Knative が ksvc にルーティング (cold start なら ~10 秒)
6. FastAPI ハンドラが DuckDB に `WHERE bbox AND year AND type` + `GROUP BY h3_latlng_to_cell(...)` を流す
7. 結果 `[{h3, event_count, total_deaths, civilian_deaths}, ...]` を JSON 返却
8. viewer の deck.gl `H3HexagonLayer` が cell id から polygon を解決して球面適応で描画

### Cold start の見積もり

| ステージ | 時間 | 内訳 |
| --- | ---: | --- |
| コンテナ起動 | ~5 秒 | Knative pod スケジューリング |
| DuckDB extension load | ~3 秒 | `h3` community ext の初回 install |
| events table build | ~5 秒 | UCDP CSV (250 MB / 463k 行) を in-memory に load |
| 1 リクエスト目 | ~10 ms | bbox + GROUP BY h3 が単一 SQL pass で完結 |
| **合計** | **~13 秒** | これ以降は 5-30 ms / リクエスト |

## なぜ MVT を捨てたか (study の核心)

最初は **`/tiles/{z}/{x}/{y}.mvt`** で hex 集約を返す形で作ったが、 すぐに 2 つの根本的問題に当たった:

### 1. MVT 矩形タイル × H3 球面 hex の境界の不整合

ベクトルタイルは Web Mercator の正方形で世界を partition する。 H3 hex は球面を六角形で覆う別の partition。 **2 つの partition は重ならない**。 hex がタイル境界をまたぐと:

- `mapbox_vector_tile.encode(quantize_bounds=tile_bounds)` が hex の geometry をタイル境界でクリップ
- 隣のタイルでは event 集計の結果として同じ hex が出てきて、 そっちでも別途クリップされる
- 結果、 **タイル境界線で hex が断ち切られた** 表示になる

これは buffer 戦略 (タイル bbox を 1 hex 分膨らませる) で軽減できるが、 高解像度では buffer のオーバーヘッドが大きく、 そもそも問題の根本は「**矩形 partition と六角形 partition の重ね合わせは無理**」 という事実。

### 2. Web Mercator × H3 球面の投影歪み

H3 は球面分割なので、 Web Mercator で平面に投影すると高緯度ほど縦に伸びる。 z=3 以下に引くと極域近くの hex が極端に縦長になる。 これは MVT で polygon を返している限り避けようがない: サーバは球面六角形を WKT で返す → MapLibre は polygon を Mercator に displaytransformation するだけ → 歪む。

### 3. MapLibre は H3 をネイティブにサポートしない

MapLibre の paint 系は polygon を fill layer に渡す前提で、 hex を「**正しく**」 描く（cell id から球面適応の polygon を計算する）レイヤエンジンを持たない。 これは設計上の選択で、 GL ベース vector tile renderer としては妥当だが、 hex 可視化には別レイヤエンジンが要る。

### 解決: hex は「タイル」 ではなく「集約結果」 として扱う

業界の標準解は **deck.gl** の `H3HexagonLayer`。 これは:

- cell id (16 進文字列) を受けて、 描画時にクライアント側で polygon を解決する
- Web Mercator への投影変換も deck.gl 側でやる (球面歪みを内部で吸収)
- タイル境界に縛られない (1 viewport = 1 fetch)

この発見を実装で示すのがこの study の本旨。 サーバは:

- **`/aggregate?bbox=...&resolution=N`** : JSON `{hexes: [{h3, event_count, total_deaths, civilian_deaths}, ...]}` 推奨経路
- **`/tiles/{z}/{x}/{y}.mvt`** : MVT 経路。 上記 1, 2 の問題が再現する **生きた標本** として残してある（README の「比較」 のため）

viewer は前者だけを使う。 後者は curl で叩いて MVT 経路の限界を体感するためのもの。

## つまり、 シリーズの位置づけ

| study | dataset | 配信形式 | 学んだ primitive |
| --- | --- | --- | --- |
| [overture-buildings-tile][prev1] | Overture buildings (S3 GeoParquet) | MVT (動的タイル) | STAC catalog で「どの file を読むか」 を解決 |
| [fsq-os-places-tile][prev2] | Foursquare OS Places (S3 GeoParquet, Fused 再 partition) | MVT (動的タイル) | Parquet `_metadata` で同じ問題を解決、 `array_has_any` で配列フィルタを fast path に乗せる |
| **ucdp-hex (この study)** | UCDP GED (in-memory CSV) | **JSON aggregate (タイル捨てる)** | **hex は MVT に乗らない、 deck.gl と組ませる** |

3 つ並べると、 「dynamic vector tile」 が万能ではなく、 **データの形と用途に合わせて配信形式を選ぶべき** という結論が立つ。

## 動かす

### ローカル開発

UCDP GED v25.1 CSV を `data/GEDEvent_v25_1.csv` に配置する (250 MB)。 z-t などにダウンロード済みなら scp:

```bash
scp z-t:/data/www/html/static/ucdp/GEDEvent_v25_1.csv data/
```

公式ダウンロード URL は https://ucdp.uu.se/downloads/ged/ged251-csv.zip (ZIP 解凍後 `GEDEvent_v25_1.csv`)。

```bash
# function サーバ (DuckDB + FastAPI、 port 8008)
uv sync
UCDP_CSV_PATH="$(pwd)/data/GEDEvent_v25_1.csv" \
  uv run python -m ucdp_hex_cng.server

# 別ターミナルで viewer 起動
cd docs && python3 -m http.server 8090
# ブラウザで http://localhost:8090/?server=http://localhost:8008 を開く
```

### コンテナ build + Knative deploy (z-t)

`data/GEDEvent_v25_1.csv` を build context に置く必要がある (Dockerfile が `COPY data/...` する)。 Knative Serving は hostPath / 任意 volume mount を許さないので、 image に CSV を baked-in する設計。 UCDP は年 1 回更新なので、 image 再 build はそのタイミングで。

```bash
docker build -t ucdp-hex-cng:0.1.0 -f docker/Dockerfile .
docker save ucdp-hex-cng:0.1.0 -o ucdp-hex-cng-0.1.0.tar
# z-t に転送 → containerd に import → kubectl apply
ctr -n=k8s.io images import ucdp-hex-cng-0.1.0.tar
kubectl apply -f k8s/ksvc.yaml
```

## ファイル構造

```
study-cng-ucdp-hex/
├── README.md
├── LICENSE.md
├── pyproject.toml          # Python project (uv)
├── .python-version         # 3.12
├── src/
│   └── ucdp_hex_cng/
│       ├── __init__.py
│       ├── server.py        # FastAPI app + /health + /aggregate + /tiles
│       ├── duckdb_query.py  # CSV -> in-memory + h3 GROUP BY
│       ├── filters.py       # bbox / year / type_of_violence parsing
│       └── mvt.py           # legacy MVT encoder (kept as a comparison)
├── tests/
│   └── test_filters.py
├── docker/
│   └── Dockerfile           # CSV is baked into the image
├── k8s/
│   └── ksvc.yaml            # Knative Service manifest
├── data/                    # gitignored; populated locally for dev/build
│   └── GEDEvent_v25_1.csv
└── docs/                    # GitHub Pages root
    ├── index.html           # MapLibre + deck.gl viewer
    └── style.json           # Esri World Imagery basemap
```

## License

MIT for this repository's source. UCDP GED v25.1 itself is distributed by the Uppsala Conflict Data Program under terms allowing academic / non-commercial reuse with citation; see https://ucdp.uu.se/downloads/ for current terms. See [LICENSE.md](LICENSE.md).
