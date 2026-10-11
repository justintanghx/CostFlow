# 留存 unsigned Setup 的 native Full Setup adapter（关闭）

缺项已分清：签名链的原生构造早已存在。现有
`cloud_derived_package_owner.worker` → `pack_verified_payload` →
`PreparedNativeOwner.__call__` → `cloud_full_setup.complete_full_setup`
调用原 compiler_arguments/staging、严格三文件与nested回读，然后由
`full_target`继续现有stub/setup/full_setup三个严格签名角色。
该路径要求真实已签内层与既有签名准入，不能拿unsigned留存包伪造completion。
独审所指缺项是数据准备preview之后的独立unsigned native构造consumer，
不是这条已存在的签名链。

在ea899caf/tree12a690bd基础上，新增
`cloud_unsigned_product.construct_retained_full_setup(outer, output, expected_source,
expected_run, expected_sha, public_ca, compiler_root, extractor, *, deadline)`。
入口字面`FULL_CONSTRUCTION_ENABLED = False`，没有caller enable参数、CLI或workflow接线。
默认在读取输入/工具、创建输出或启动子进程前拒绝。没有私钥、证书导入、installer执行、
网络/API或新增签名目标；没有要求签名profile或最新六job CI来完成数据准备。

实现复用：
- 原`prepare_retained_full_setup`重新完整读取原artifact/CRC/source/全部成员与embedded full，
  调原`stage_public_inputs`产生preview及四文件staging；同一调用直接消费，不能恢复live signer。
- 固定锁字节、compiler 6.4.0及完整compiler/extractor分布在每次工具调用前后复核。
  原ready/enabled/windows_qualified仍false，未伪造资格字段。复用原compiler_arguments编译一次，
  输出仅一个固定名EXE，适用现有package_total_bytes上限。
- 原`cloud_full_setup.command`沿用OwnedCommand及公共child_environment和同一deadline。
  每个子进程必须确认tree cleanup；不向子进程传送凭据或调用legacy builder main。
- 将原reader的字节处理body抽为内部`_extract_known_public_bytes`；正常`extract_known`保留
  完整既有操作准入。关闭adapter使用未改资格字段的固定锁，执行同一版本/list/CRC/byte检查，
  再调用原`verify_inno_payload_bound`验证全部三文件与Setup中的原embedded full。
- 原`cloud_full_setup.cleanup`仅增加枚举参数`published_directory='unsigned'`；默认signed
  行为不变。正常/确认停止后的失败只删除字面已知native临时文件；失败时删除本次unsigned候选。
  未知文件或未确认进程终态保留并报告cleanup失败，绝不以宽泛删除掩盖问题。

14项新增离线合同测试：13项一次完成，追加1项post-copy拒绝/字面清理；
原9项数据准备与前一wrapper测试未重跑。只替换OwnedCommand观察接口和合成fixture输入，
实际共享reader、原artifact/member/source/nested检查与staging/cleanup运行。
未启动native binary、Actions、pack/build/signing。Ruff与4文件AST通过。
初次fixture把合成CA比较替换作用于原source policy过早导致失败；已局限到nested公开字节检查，
原失败记录留在消费者目录，未改生产signer。测试成功不是真实Windows、产品或签名验收。

原件已在dot云计算机通过官方Library流程取得，协调方报告产品209733641B及实测SHA
`aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a`匹配历史值。
本消费者仍未读到产品/独立回执正文，其下载失败只属于此执行器路径，不表示原件丢失。
停止重复下载、不重建。实际原包source/receipt与native终态仍需独立实际验收。

最小剩余接线是：在能取得原件的受支持环境先运行原数据准备；未来单独审查本关闭adapter
与现有公开诊断workflow的固定调用、准确source pins及单次Windows运行授权。
目前未增加或激活workflow、profile、固定tag、Signing/QA准入或三角色权限。
现有签名链不消费unsigned preview；该adapter也不提供签名completion或权限扩展。
