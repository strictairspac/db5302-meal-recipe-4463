# 结构升级

`src/models/tables.py` 定义关系结构。API 启动时先由 `MetaData.create_all` 补齐缺失的表，再调用 `migrations/runner.py` 的 `upgrade()` 对已存在的表做幂等的列级升级，因此旧演示卷可直接重启升级，重复执行不会报错。

已包含的升级：

- `business_runs.expansion_id`：批次与共用路径展算 `recipe_expansions` 的关联列及索引。新卷由建表语句直接包含，旧卷由 `upgrade()` 补列。

需要进一步做表结构演进时，在 `runner.py` 中继续追加带存在性判断的幂等步骤，并在 `tests/test_migration.py` 覆盖旧结构升级与重复执行。

