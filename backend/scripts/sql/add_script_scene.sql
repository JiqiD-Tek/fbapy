-- MySQL / PostgreSQL 通用。部署新增 scene 字段的代码前执行一次。
-- 历史记录保持 NULL，不根据标题、摘要或备注推断场景。
-- 应用启动的 create_all 不会更新已有表结构。
ALTER TABLE u_script ADD COLUMN scene VARCHAR(32) NULL;
CREATE INDEX idx_script_scene ON u_script (scene);
