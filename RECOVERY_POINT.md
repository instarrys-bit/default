# 唯一恢复记忆点

- 唯一配置文件：`modules/uu.conf`
- 恢复基准分支：`main`
- 基准文件 Blob SHA：`1204c512a69efdbaf79a67925810c91ca58448ce`
- 基准文件地址：https://github.com/instarrys-bit/default/blob/main/modules/uu.conf
- 建立时间：2026-12-15（Asia/Taipei）

## 恢复规则

1. 本仓库当前 `modules/uu.conf` 的上述 Blob SHA 是唯一恢复基准。
2. 后续若配置损坏、误改或需要回滚，只能以该基准文件内容恢复；不得把旧版 `ss.conf`、其他历史提交、PR 分支或临时副本作为替代恢复点。
3. `uu.conf` 是受保护的用户配置。自动化只允许维护规则集，不得改写 `uu.conf` 中的用户规则、代码、原有功能或配置结构。
4. 如用户明确指定新的唯一恢复点，才更新本文件中的基准 SHA 和相关信息。
5. 本标记文件只记录恢复指针，不修改 `modules/uu.conf` 本身。
