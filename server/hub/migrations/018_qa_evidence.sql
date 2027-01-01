CREATE INDEX hub_qa_by_candidate ON hub_operation(project_id,request_key) WHERE kind='qa';
CREATE INDEX hub_completed_receipts ON hub_audit(project_id,object_id) WHERE event='completed';
