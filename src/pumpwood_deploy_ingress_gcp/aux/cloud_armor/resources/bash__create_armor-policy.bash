echo "Creating regional Cloud Armor policy ({armor_policy_name})..."
gcloud compute security-policies create "{armor_policy_name}" \
  --region="{region}" \
  --type=CLOUD_ARMOR \
  --project="{project_id}" \
  || echo "Security policy already exists (continuing)"

echo "Reconciling Cloud Armor IP rules..."
{armor_rules_sync}