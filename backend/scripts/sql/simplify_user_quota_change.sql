-- MySQL / PostgreSQL 通用。删除旧字段前确认历史用量和备注已按需备份。
-- 应用启动的 create_all 不会删除已有字段，需要单独执行本脚本。
ALTER TABLE u_user_quota_change
    DROP COLUMN updated_time,
    DROP COLUMN remark,
    DROP COLUMN usage_metrics;
