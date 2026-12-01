## 改动说明

<!-- 这个 PR 做了什么？为什么需要？ -->

## 关联 Issue

<!-- 例如 Closes #12 -->

## 验证方式

<!-- 你如何验证的？测试命令、复现路径、截图都可以 -->

- [ ] `python -m compileall -q .` 通过
- [ ] `python -m unittest discover -s tests -v` 通过（含版本守卫）
- [ ] `python -m unittest tests.test_version_consistency -v` 通过
- [ ] 文档改动已通过 `mkdocs build --strict`（或至少 `DocsStructureTest` 通过）
- [ ] Android `python android/build_apk.py --clean` 通过（如涉及）
- [ ] 改版本号时只改 `version.py`，并已同步 README / docs/index.md / installer.iss /
      CHANGELOG 顶部 / Issue 模板示例 / AndroidManifest / build_apk.py
- [ ] 已自查不会提交密钥、签名材料、构建产物或个人信息

## 合规自查（涉及时勾选）

- [ ] 新增文件已确认许可证兼容 Apache-2.0（不接受 GPL/AGPL 代码）
- [ ] 我对本 PR 的贡献按 Apache-2.0 授权，且有权提交（无雇主权利冲突）
- [ ] 引用的第三方规则/数据已注明原许可（如 winapp2 的 CC BY-NC-SA）
- [ ] 未使用 `合枢 HS` / `HeShu HS` 名称与图标发布衍生版本（见 TRADEMARK.md）

## 敏感模块（需两位审查）

- [ ] 本 PR 未改动加密/协议/删除逻辑/权限/CI；若改动，已在描述中说明并请求第二位 reviewer

## 备注

<!-- 可选：兼容性、已知限制、后续计划 -->
