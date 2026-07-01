# 卡顿修复 · 真机验证速查(发版后照此读 perf.log)

> 这份文档的唯一目的:发版后,owner 在自己机器上跑一会儿、导出 `perf.log`,**照下面的标记一眼判断**
> P1/P3/编辑三块到底有没有生效——不靠任何人的"猜测 X 秒",只认你机器上的真实数字。

## 1. perf.log 在哪 / 怎么拿
- 路径(安装版):`%APPDATA%\CostFlow\logs\perf.log`(超 8MB 自动滚动成 `perf.log.1`)。
- 默认**开**;若要关:环境变量 `COSTFLOW_PERF_LOG=0`。
- 拿法:正常用软件 10–20 分钟(切几次视角、改几个格、改一次字典或合同、导一次数据源),关掉软件,把 `perf.log` 发我。

## 2. 三块各看哪一行

### ① P1 空转(后台同步不再每 20 秒卡)
找:`[perf] sync.tick.end <ms> idle_skipped=<True/False> applied=<n> cell_state=<n> ...`
- **好**:没人改东西的那些 tick,`idle_skipped=True` 且 `<ms>` 是**几十 ms**(如 `30ms`)。
- **坏(P1 没生效)**:`idle_skipped=False` 且 `<ms>` 仍是 **~1000–1400ms**,频繁出现。
- 备注:`idle_skipped=True` 需要服务器那条 `cf_any_changes` RPC 已建(你已跑过、验过返回 `t`)；它只表示镜像表逐表 pull 被跳过，`cell_state` / 源数据 / 审计车道仍会继续跑。若别的电脑只改了单元格，看这一行的 `cell_state=<n>`。

### ② P3 导入风暴(改字典/合同不再"导入完成"全量重拆 30k)
改一次字典(科目释义)或合同台账后,找:
- **好**:出现 `[perf] incremental_recog_realign reason=dict/contract ... <ms> (no full resplit)`,
  且**同期不出现** `split_worker.split` 的几十秒大耗时。
- **坏(P3 没生效)**:改字典/合同后出现 `[perf] split_worker.split <几万>ms`(= 走了旧的全量重拆)。

### ③ 编辑 / 切视角卡
改一个格、或来回切视角,找:
- `[perf] v2_refresh.build_rows <ms> ...` 和 `[perf] grid_build_worker.cost_code <ms> ...`
- **好**:`<ms>` 在 **~1000–2300ms**(后台异步,不冻界面)。
- **坏**:`<ms>` 仍是 **10000ms 以上**(被同步抢锁饿死;若 P1 生效了这个不该再发生)。
- `[perf] v2_refresh.footer <ms>`:切**同一**视角第二次应秒回(footer 缓存命中,不再每次 0.6–1.1s)。

## 3. 一句话判读
- 空转 tick 几十 ms + 改字典走 `incremental_recog_realign(no full resplit)` + 编辑 build_rows ~2s
  → **三块都生效**,卡顿这件事可收。
- 任何一条还是旧的大数字 → 把那几行发我,我**照着那个数字**定位修(不再猜)。

> 注:本软件 ≤10 人、基本无两人同改一行,所以 perf.log 里几乎不会出现冲突/OCC 相关耗时;
> 同步层的 OCC/冲突箱/对账是冷路径,不在卡顿验证范围内。
