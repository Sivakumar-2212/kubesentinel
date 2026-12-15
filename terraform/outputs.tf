output "dashboard_url" {
  value = "http://${aws_eip.node.public_ip}"
}

output "instance_id" {
  value = aws_instance.node.id
}

output "deploy_role_arn" {
  value = aws_iam_role.deploy.arn
}

output "shell_command" {
  value = "aws ssm start-session --region ${var.region} --target ${aws_instance.node.id}"
}
