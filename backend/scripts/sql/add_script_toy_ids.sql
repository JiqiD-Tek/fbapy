-- MySQL 8.0.13+ / PostgreSQL。部署新增 toy_ids 字段的代码前执行一次。
-- 历史记录填充空数组；新建及修改台词时由 script_service 维护关联玩偶列表。
-- 应用启动的 create_all 不会更新已有表结构。
ALTER TABLE u_script ADD COLUMN toy_ids JSON NOT NULL DEFAULT ('[]');
