-- PostgreSQL：已有表部署前执行；新建数据库由模型创建这些列。
-- tag_id 无法转换成 NDEF 用户区镜像，保留旧列和数据；新列初始为 NULL。
-- 未建立 u_card 时无需执行第二组语句。
ALTER TABLE u_toy ADD COLUMN IF NOT EXISTS ndef_bytes BYTEA;
COMMENT ON COLUMN u_toy.ndef_bytes IS 'NDEF 有效 TLV 原始字节（含 FE、不含填充零），最大 128 字节';
ALTER TABLE u_card ADD COLUMN IF NOT EXISTS ndef_bytes BYTEA;
COMMENT ON COLUMN u_card.ndef_bytes IS 'NDEF 有效 TLV 原始字节（含 FE、不含填充零），最大 128 字节';
