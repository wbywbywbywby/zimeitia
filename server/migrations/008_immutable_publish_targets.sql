-- 升级前确认现有有效记录与原先批准的目标相符。历史快照保留供审计。
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM publish_confirmations c
        JOIN publish_plans p ON p.id = c.plan_id
        JOIN releases r ON r.id = p.release_id
        WHERE c.valid AND p.status = 'confirmed' AND (
            c.plan_snapshot->'channels' IS DISTINCT FROM p.channels
            OR c.plan_snapshot->'account_ids' IS DISTINCT FROM p.account_ids
            OR c.plan_snapshot->>'xhs_product_id' IS DISTINCT FROM r.xhs_product_id
            OR c.plan_snapshot->>'wechat_product_id' IS DISTINCT FROM r.wechat_product_id
        )
    ) THEN
        RAISE EXCEPTION '现有发布确认与计划或成品不一致，请重新预览确认后再迁移';
    END IF;
END $$;

ALTER TABLE publish_confirmations ALTER COLUMN plan_snapshot DROP NOT NULL;

-- 发布计划通过 release_id 引用两份成品。只允许撤销旧计划并创建新计划。
CREATE FUNCTION reject_publish_target_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '发布目标不可原地修改，请重新预览确认' USING ERRCODE = 'check_violation';
END $$;

CREATE TRIGGER immutable_publish_plan
BEFORE UPDATE ON publish_plans FOR EACH ROW
WHEN (ROW(OLD.id, OLD.project_id, OLD.release_id, OLD.mode, OLD.channels, OLD.account_ids)
      IS DISTINCT FROM ROW(NEW.id, NEW.project_id, NEW.release_id, NEW.mode, NEW.channels, NEW.account_ids))
EXECUTE FUNCTION reject_publish_target_change();

CREATE TRIGGER immutable_release_products
BEFORE UPDATE ON releases FOR EACH ROW
WHEN (ROW(OLD.id, OLD.project_id, OLD.source_version_id, OLD.xhs_product_id, OLD.wechat_product_id)
      IS DISTINCT FROM ROW(NEW.id, NEW.project_id, NEW.source_version_id, NEW.xhs_product_id, NEW.wechat_product_id))
EXECUTE FUNCTION reject_publish_target_change();
