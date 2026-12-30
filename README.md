# 数据速查 · Data QuickLook

持久目录统一为同级工作区的 `工作台数据/database/quicklook/`；独立运行与门户运行读取同一位置。可用 `PLANHUB_DATA_ROOT` 指定数据根（相对路径按应用根解析），应用原有显式数据目录参数继续优先。程序发布不携带业务数据库；发布版使用 `planhub-runtime/database/quicklook/`。共享 Excel 仍在原共享目录，数据库集中不改变业务口径。首次升级必须停服迁移，旧目录改名为 `.pre-central-*` 恢复备份，不再参与运行。

仓库保存应用源码。换机时将仓库检出到 `Project/数据速查/`，从 Project 根重建共享 Python 环境；共享原件、已上传 Excel 和数据库分别迁移。在服务停止后复制完整的 `工作台数据/database/quicklook/`，即可同时保留仓库数据、识别规则及上传原件。

通过网页导入 Excel 的数据查询与图表分析工具。主入口为独立网页：数据概览、数据管理、图表展示、收藏的分析。读取和分析不会修改原始 Excel。

源码仓库为 [Data_QuickLook](https://github.com/rabbittttt/Data_QuickLook)。在 Project 根执行 `git clone https://github.com/rabbittttt/Data_QuickLook.git 数据速查`，后续在仓库内执行 `git pull`。

## 安装与启动

所有项目默认共用所在 `Project/.venv`。新电脑先安装 Python 3.11 或更新版本（共享环境要求），在 `Project` 根目录双击“初始化共享环境.cmd”重建共享环境并安装依赖。项目位于 `Project/数据速查/` 时，也可在本项目目录手动安装依赖、启动服务：

```powershell
..\.venv\Scripts\python.exe -m pip install -r requirements.txt
..\.venv\Scripts\python.exe server.py
```

换电脑后应重新创建 `Project/.venv`，不要直接复制旧电脑的虚拟环境。整体移动 `Project` 时保留项目与共享目录的相对位置；`Project` 的上级目录和盘符可以不同。

`启动数据速查.cmd` 从脚本所在目录向上找到最近名为 `Project` 的目录，固定使用其中 `.venv\Scripts\python.exe`，忽略子项目自己的 `.venv`，也不回退 PATH 或 Codex Python。可用 `DATA_QUICKLOOK_PYTHON` 显式指定其他解释器文件；相对路径按本项目目录解析。启动脚本检查 Python 3.11 或更新版本，以及主服务依赖 `pandas` 和 `openpyxl`。旧版界面的额外依赖列在 `requirements-legacy.txt`。

也可双击 `启动数据速查.cmd`，服务启动后会自动用默认浏览器打开 [本地分析页](http://127.0.0.1:9473)；命令行使用 `..\.venv\Scripts\python.exe server.py --open-browser` 效果相同。重复双击时，如服务已运行，会直接打开现有页面。首次启动的命令窗口需保持打开，服务仅监听本机 `127.0.0.1:9473`。

更新代码后普通刷新网页即可检查新版页面、样式、脚本和图标：静态资源按文件内容自动生成版本号，未变化的内容仍可复用缓存。若更新包含 `server.py` 等 Python 后端代码，需先重启服务。已打开的页面不会自动重载，以保留正在编辑的内容；“同步数据”仍只负责 Excel 数据更新。

## 文件导入与更新

点击“导入文件”批量上传 `.xlsx`、`.xlsm`，单个最大 256 MiB。系统将文件统一保存在持久目录的 `uploads/`，前台无需填写服务器磁盘路径。同名上传需要确认覆盖，文件在确认期间发生变化时需再次确认。损坏或中断的上传不会替换原文件。

上传成功后服务自动处理已登记的上传文件，网页跟踪进度并更新。点击“同步数据”可重试处理已上传文件。共享数据目录为专用自动来源，每 5 分钟检查一次新增和变化的 Excel 与订单预处理结果；发现变化后至少观察 60 秒，文件修改时间和大小保持一致才入库，继续变化则重新计时。解析前后再次核对版本，失败时保留上次成功的数据。其他本地目录不自动接入新文件。网页可见时每 5 分钟检查已入库的数据；切回工作台中的数据速查或浏览器标签时立即检查。

旧版已入库的数据继续可查。旧 input_file 及旧工作区目录设置已退出运行，原表入口读取共享来源（含订单预处理库）和上传目录。上传只覆盖系统上传目录中的同名文件。正在编辑的图表发现更新时，保留草稿并允许手动载入更新。

共享目录默认使用 `PLANHUB_DATA_ROOT/shared/`；未设置 `PLANHUB_DATA_ROOT` 时使用项目同级的 `工作台数据/shared/`。指定 `SHARED_DATA_ROOT` 可直接选择其他共享根。服务递归扫描其中支持的 `.xlsx` 和 `.xlsm`。服务启动即执行第一次检查，已入库且未变化的文件跳过，新增和变化文件均需经过稳定观察。原表列表会列出稳定的共享工作簿，即使暂未识别出数据区域。

### 订单汇总的 SQLite 与 Excel 来源

服务默认读取共享根上一级的 `database/order-preprocess/order-preprocess.sqlite3`（八类订单报表）和 `database/forecast/sales-summary.sqlite3`（销量数据汇总）。可用 `ORDER_PREPROCESS_DB`、`FORECAST_SUMMARY_DB` 覆盖，相对路径按共享根上一级解析。在启动服务前设置 `ORDER_SOURCE_MODE`。

- `auto`（默认）逐份优先读取契约 2.0 的八类已发布结果以及销量汇总 v2 SQLite 库；在缺库或有效库中某报表未发布时使用对应 Excel。已发布报表不拼接历史分册，库异常或旧格式停止刷新不回退。
- `database`（显式选择，`sqlite` 同义）仅读取契约 2.0 的八类已发布结果与销量汇总数据库。缺少当期报表时提示缺数据。旧格式停止刷新，不读同名 Excel。
- `excel` 仅读原始文件，不访问订单预处理库或销量汇总数据库。其余类别的共享 Excel 与手动上传文件在三种模式下均沿用原流程。

服务只读访问来源库。库被锁定、结构异常或结果未写完整时跳过该次共享刷新，保留已入库数据及上次稳定的原表，等待下一轮检查。新接口从 `op2_current` 读取发布目录，按每份报表的 `revision` 比较变化和确认稳定性。仅变更的报表按主体、期次、粒度、业务表映射到本地数仓，独立呈现总计和近 28 天。导入前后核对发布版本，按报表事务提交。搜索、图表和原表分页共同读取已提交的数据，整个流程不生成中间 Excel。

逻辑表标识包括共享文件路径、主体键、期次、粒度和业务表类别。Excel 区域和逻辑表分开保留，旧收藏仍可按原标识查看已入库数据，原有 Excel 识别规则在切回时生效，不直接套用到业务表。

## PlanHub 正式发布

从数据速查项目根目录构建版本包。发布目录已存在时，构建会停止，避免覆盖现有版本。

```powershell
$version = Read-Host '输入新发布版本'
..\.venv\Scripts\python.exe -B scripts/build_release.py --version $version
```

默认输出为 `output_file/releases/quicklook-<版本>`，外层只有 `app-release.json` 和 `payload/`。清单记录每个发布文件的大小及 SHA-256。Python 运行时及其依赖安装在版本目录外，按 `payload/requirements.txt` 安装。

沿用原数据时，先停止旧实例并备份持久目录。工作台正式版由交付包的 Docker 启动入口管理，数据保存在包外 `planhub-runtime/database/quicklook/`，服务日志由门户集中在 `planhub-runtime/logs/quicklook/`。以下命令用于单独核验构建产物，从数据速查原项目根目录执行并复用上面的 `$version`。发布目录放到其他位置时，将 `$release` 改为实际发布包路径。

```powershell
$release = (Resolve-Path "./output_file/releases/quicklook-$version").Path
$python = (Resolve-Path '../.venv/Scripts/python.exe').Path
$env:DATA_QUICKLOOK_DATA_DIR = (Resolve-Path '../工作台数据/database/quicklook').Path
$env:SHARED_DATA_ROOT = (Resolve-Path '../工作台数据/shared').Path
$env:DATA_QUICKLOOK_PUBLIC_PREFIX = '/quicklook/'
$env:DATA_QUICKLOOK_PUBLIC_ORIGIN = 'https://planhub.example.com'
& $python -m pip install -r (Join-Path $release 'payload/requirements.txt')
& $python -B -u (Join-Path $release 'payload/server.py') --port 9473
```

- `DATA_QUICKLOOK_DATA_DIR` 指定持久目录，内含 `warehouse.db`、`recognition.json` 和上传原件 `uploads/`。版本切换时让旧实例退出，再用同一持久目录启动新实例。
- `SHARED_DATA_ROOT` 指向包含「订单汇总」「原始销量」等子目录的共享根。显式相对值按来源基目录解析：优先 `DATA_QUICKLOOK_SOURCE_BASE`，其次为显式 `DATA_QUICKLOOK_DATA_DIR` 的上一级，均未指定时为项目目录。留空则使用 `PLANHUB_DATA_ROOT/shared/` 或默认的 `../工作台数据/shared/`。工作台正式启动时会传入实际路径。
- 门户固定入口为 `/quicklook/`，整个子树代理到本机服务 `127.0.0.1:9473`。代理保留或剥离前缀均可，须保留查询参数、请求方法、上传正文和内容长度。页面内的资源、接口和跳转均使用相对地址，网关可将入口挂在其他路径下（如 HIMA 内嵌的 `/hima-apps/<会话>/quicklook/`）。导入上限为 256 MiB。CSV 和图表图片由浏览器根据已加载的数据生成。
- 将 `DATA_QUICKLOOK_PUBLIC_ORIGIN` 设为实际门户的协议、域名及非默认端口。后端仅接受回环 Host 或该配置指定的 Host，写入请求的 Origin 须与门户来源或本地 HTTP 来源匹配。健康检查使用后端 `GET /healthz` 或门户 `GET /quicklook/healthz`，返回 `{"ok":true,"app":"quicklook"}`。
- 门户侧只需确认固定入口、通用前缀代理、上传限制和健康探针。后续升级时切换服务指向新版 `payload/server.py`，沿用原持久目录、监听端口和公共前缀，然后重启数据速查。新增前缀内接口不需要另加代理规则。

## 查看原始数据

在“数据管理”选择文件、Sheet 和“此 Sheet 已识别区域”。选择具体区域时仅展示该区域，选择“整个 Sheet”查看原始单元格；支持行列分页和跳转。

工作表目录包含可见、隐藏及深度隐藏 Sheet，不过滤辅助页。文件保存后，网页在切回时或可见期间的定时检查中发现目录变化，再重新读取原表；已导入的区域与图表数据在自动同步完成后更新（共享来源后台每 5 分钟检查一次，文件稳定 60 秒后同步）。点击“同步数据”或“保存并同步”时，网页会短暂检查同步完成状态，完成后立即载入更新并停止这次状态检查，不必等待下一个 5 分钟周期。图表正在编辑或弹窗打开时，先保留输入并提示载入更新；离开图表页后，这份草稿不会阻止原表页刷新。新增、改名或删除 Sheet 会重新核对当前目录，失效选择会明确提示。

“字段、筛选与导出”针对当前识别区域操作；识别不正确时使用“修正识别”，或在图表设置中“核对原表 / 修正区域”。手动规则以指定区域的首行为字段名，保存固定范围；新增数据超出范围时需相应扩展。

已删除或改名 Sheet 的旧手动规则会跳过并提示，不会阻止其他 Sheet 更新；规则保留，不修改源文件。当前 Sheet 上超出范围等无效规则仍会报告错误，不会悄悄截断数据。

## 生成与对比图表

1. 进入“图表展示”，按 **文件 → 工作表 → 数据区域** 选择来源。车型不是固定参数；它与区域、门店、版本等一样，只是表中可选的字段或系列。
2. 在统一的“选择指标 / Y 轴”中搜索、多选列名或行名。例如“销量”既可以是一个列字段，也可以是横排月份下面的一行。系统优先展示自动识别的指标方向，选中后按对应方向读取数值，并显示“横轴标签 → 数值”样本。
3. “横轴 / X”随所选指标显示：列指标可选择维度并拆分车型、门店等对比项；行指标可勾选时间或分类列，或批量选择连续区间。行、列指标可以混选，不兼容的横轴自动独立分面。字段与指标均可搜索、全选、清空；全选搜索结果包含全部分页，不限制为 8 条。
4. 在“本次操作”明确选择生成主图、加入已有对比、替换当前图表或更新所选系列。预览与该操作一致，点击对应主按钮后才应用；“取消预览”保留已应用图表。
5. 展开“管理已应用系列”可编辑或移除系列。先应用一组，再新建并更换表格、参数或筛选值，可跨表对比。“撤销上次图表改动”恢复本次页面会话中的上一步已应用改动，不是多级历史。

主图支持自动、柱状、折线、独立分面及数值表，支持切换 X / Y 显示方向。高级设置位于主图上方，可调整统计方式、多条件筛选、名称和横轴顺序；“数据读取方式”默认自动，也可限制为列指标或行指标。行标识识别不正确时，可修正多级标识字段，或按原始数据行号独立展示。切换 X / Y 仅改变图表方向，不会转置源 Excel。

“本表分析建议”只依据当前数据表和已选参数生成趋势、排名或构成图，不会推荐其他表。推荐图用于辅助查看，主图参数仍在上方统一设置。

系列数量较多时保留全部选择并提示拥挤；分面图每页最多展示 6 张，可翻页查看。图表图片导出当前可见页；数值 CSV 包含当前筛选与聚合口径下的全部系列和数据行，不受图表分页或显示条数限制。页面数值表仅预览前 300 行。

## 统计口径与保存

- 自动统计是可修改的启发式默认值：普通数值通常求和，文本或编码通常非空计数，比例、价格等通常平均，累计字段通常取“最新值”。“最新值”指原表末行有效值，不自动按日期重排记录；库存等业务指标应自行核对口径。
- “总体比例”需在逐行模式选择分子和分母，按有效配对记录的分子合计除以分母合计；普通平均比例不等于总体比例。分母为零或缺少有效配对时留空。
- 缺失值不补零。不同时间粒度或年份口径自动独立分面；无年份月份不会推断跨年年份。同名字段、相同单位及实际 / 预测等业务口径仍需人工确认。
- 数值明细可选择相对第一组计算差值和变化率，前提是口径与单位相同；基准为零或缺失时变化率留空，不兼容的时间轴不计算组间差值。
- “保存分析”只保存已应用设置。当前对比与收藏保存在当前浏览器的本地存储，不是服务器共享配置，也不是数据快照；更换浏览器或清理站点数据可能丢失设置。收藏再次打开时使用最新已导入数据。
- 编辑预览或打开弹窗期间发现源数据更新，会提示“发现新的源数据”，当前输入先保留。点击“载入更新并核对”后再检查字段、筛选与系列；失效选择会提示修正，不自动替换成其他数据。

## 能力边界与文件位置

- 不直接支持 `.xls`；请先另存为 `.xlsx`。复杂多行表头、大量合并单元格、无字段名或仅以颜色表示业务含义的表格，不能保证自动识别正确，需手动修正区域和映射。
- 原表预览展示单元格内容及合并布局，不渲染内嵌图片、图表和完整 Excel 样式。公式使用文件上次保存的缓存结果，本工具不负责重新计算 Excel 公式。
- 跨表对比是各系列独立聚合后对齐，不会自动关联明细行、统一业务口径或推断销量下降原因。新版网页没有大模型自然语言分析入口。
- 数据库和识别规则位于持久目录，上传原件保存于其中的 uploads/。导入失败时保留上次成功的数据。
- 新版前端位于 `web/`，服务为 `server.py`，图表使用本地 ECharts 库并保留上游许可声明。

## 验证

在项目根目录运行全部 Python 与前端回归测试。下面在临时目录初始化测试仓库和共享来源，测试退出后恢复当前 PowerShell 的路径设置。

```powershell
$testRoot = Join-Path $env:TEMP ('quicklook-tests-' + [guid]::NewGuid())
$oldData = $env:DATA_QUICKLOOK_DATA_DIR
$oldShared = $env:SHARED_DATA_ROOT
try {
    $env:DATA_QUICKLOOK_DATA_DIR = Join-Path $testRoot 'state'
    $env:SHARED_DATA_ROOT = Join-Path $testRoot 'shared'
    ..\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw 'Python 测试失败' }
} finally {
    $env:DATA_QUICKLOOK_DATA_DIR = $oldData
    $env:SHARED_DATA_ROOT = $oldShared
}
Get-ChildItem tests/test_*.cjs | ForEach-Object {
    node $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "测试失败：$($_.Name)" }
}
```

推送及拉取请求会触发 GitHub Actions。验收使用临时发布包和单独的数据目录，记录门户导入与查询、接口耗时、图标摘要，以及桌面和窄屏组件截图。当前版本的截图和结果保存在 `quicklook-verification` 构件中。需要手动比对历史截图时，安装 Pillow 并使用 `--baseline` 指定已有截图目录。

本机复验需要额外的测试依赖。输出目录必须是新目录。

```powershell
..\.venv\Scripts\python.exe -m pip install -r requirements.txt playwright
..\.venv\Scripts\python.exe -m playwright install chromium
..\.venv\Scripts\python.exe -B scripts/verify_portal.py --output "$env:TEMP/quicklook-check-$(Get-Date -Format yyyyMMddHHmmss)"
```

## 旧版兼容入口

保留原 Streamlit 页面供兼容使用：

```powershell
..\.venv\Scripts\python.exe -m pip install -r requirements-legacy.txt
..\.venv\Scripts\python.exe -m streamlit run app.py
```

旧入口与新版网页不是同一套界面，不包含上述全部图表映射与交互改进；日常使用建议启动 `server.py`。旧版的规则式问数不代表新版已实现大模型分析能力。


解析签名跟踪 Excel 识别代码、pandas 与 openpyxl 的安装版本及入库存储格式版本。修改搜索、部署路径或旧版界面依赖不会使已入库文件重新解析。变更入库字段的含义或存储格式时，应同步更新 `excel_parser.py` 中的 `STORAGE_FORMAT_VERSION`。切换到新的签名规则后，首次同步会重新核对并解析原有文件。
