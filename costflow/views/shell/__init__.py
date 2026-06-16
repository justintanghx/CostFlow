"""CostFlow 外壳（shell）组件包 —— 大改造 Part 1（外壳 + 导航 + 数据表视觉）。

本包只放「外壳 / chrome」相关的纯视图与主题：登录窗、侧边栏、顶部菜单栏、细工具条、
主题令牌等。数据引擎与各视角计算一律留在原处（presenter / services / grid）。

★ 不要在本 ``__init__`` 里 import 子模块（shell 的部分组件会 import grid，而 grid 又
会 import 本包的 theme —— 保持 ``__init__`` 为空可避免循环导入；按需 ``from
costflow.views.shell.theme import ...`` 取用）。
"""
