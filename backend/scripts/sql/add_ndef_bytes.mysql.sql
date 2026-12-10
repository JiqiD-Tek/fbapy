-- MySQL：已有表部署前执行一次；新建数据库由模型创建这些列。
-- tag_id 是旧标签标识，无法转换成 NDEF 用户区镜像。保留旧列和数据，ndef_bytes 初始为 NULL。
-- 仅对尚未包含 ndef_bytes 的表执行对应语句；未建立 u_card 时无需执行第二条。
ALTER TABLE u_toy ADD COLUMN ndef_bytes BLOB COMMENT 'NDEF 有效 TLV 原始字节（含 FE、不含填充零），最大 128 字节';
ALTER TABLE u_card ADD COLUMN ndef_bytes BLOB COMMENT 'NDEF 有效 TLV 原始字节（含 FE、不含填充零），最大 128 字节';
