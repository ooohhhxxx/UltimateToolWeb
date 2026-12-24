# frontend/src 说明

`frontend/src/` 是早期自研 Vue3 版界面的源码（`npm run build` 可构建），**不是当前发布版本的前端源码**：

- 正式发布界面来自原版 v1.1.9 构建产物 `frontend/v1.1.9-dist/`（配合 `scripts/patch_frontend.py` 与 `assets/utw-*-fix.js` 补充脚本）。
- 自研版功能少于原版（缺部分页面能力），`scripts/build_vue_frontend.bat` 仅供实验/参考，默认发布流程不会执行它。
- 如误执行该脚本会覆盖 `backend/static`，请随后重新运行 `scripts/build_release.bat` 恢复正式产物。

保留 `src/` 仅作历史参考；后续界面改动请优先沿用「原版产物 + 幂等补丁」方式，避免两套实现分叉。
