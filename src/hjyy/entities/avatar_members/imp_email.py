"""TW EmailService / player_avatar rpc bindings for the mail inbox (Wave 2B)."""
from hjyy.services import mail
from .registry import Method

ROUTES = {
    'rpc_email_pull_emails': Method(mail.handle_pull, (3,), 'catalog'),
    'rpc_email_set_emails_read': Method(mail.handle_read, (2,), 'catalog'),
    'rpc_email_delete_emails': Method(mail.handle_delete, (2,), 'catalog'),
    'rpc_email_receive_email_reward': Method(mail.handle_claim_one, (2,), 'catalog'),
    'rpc_email_receive_multi_emails_reward': Method(mail.handle_claim_multi, (2,), 'catalog'),
    'rpc_client_notify_receive_email': Method(mail.handle_notify_receive, (1,), 'catalog'),
    'rpc_email_send_box_pull_emails': Method(mail.handle_send_box_pull, (2,), 'catalog'),
    'rpc_email_send_box_delete_emails': Method(mail.handle_send_box_delete, (1,), 'catalog'),
}
