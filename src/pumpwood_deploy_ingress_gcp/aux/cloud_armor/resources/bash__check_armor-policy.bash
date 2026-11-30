echo "Cloud Armor policy status:"
gcloud compute security-policies describe "{armor_policy_name}" \
  --region="{region}" \
  --project="{project_id}" \
  --format="yaml(name,type)"

echo "Cloud Armor rules:"
gcloud compute security-policies describe "{armor_policy_name}" \
  --region="{region}" \
  --project="{project_id}" \
  --flatten="rules[]" \
  --format="table(rules.priority,rules.action,rules.description)"