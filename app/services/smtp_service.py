import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Dict, Any, Optional
from app.config import get_setting

def get_smtp_config():
    return {
        "host": get_setting("smtp_host", "smtp.gmail.com"),
        "port": int(get_setting("smtp_port", "587") or "587"),
        "user": get_setting("smtp_user", ""),
        "password": get_setting("smtp_password", ""),
        "from_email": get_setting("smtp_from_email", "") or get_setting("smtp_user", ""),
        "from_name": get_setting("smtp_from_name", "LTSS Knowledge Management Tool"),
        "use_tls": get_setting("smtp_use_tls", "true").lower() in ["true", "1", "yes"]
    }

def test_smtp_connection(host: str, port: int, user: str, password: str, use_tls: bool, to_email: str) -> Dict[str, Any]:
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=10)
        else:
            server = smtplib.SMTP(host, port, timeout=10)
            if use_tls:
                server.starttls()
        
        if user and password:
            server.login(user, password)
            
        msg = MIMEMultipart()
        msg['From'] = f"LTSS Tool <{user or 'test@example.com'}>"
        msg['To'] = to_email
        msg['Subject'] = "[LTSS Tool] SMTP Connection Test Successful"
        
        body = (
            "Hello,\n\n"
            "This is a test email from your LTSS Multimodal Documentation Tool.\n"
            "Your SMTP settings have been verified successfully and are ready to send SME approval requests.\n\n"
            "— LTSS Knowledge System"
        )
        msg.attach(MIMEText(body, 'plain'))
        
        server.send_message(msg)
        server.quit()
        return {"success": True, "message": f"Test email sent successfully to {to_email}!"}
    except Exception as e:
        return {"success": False, "error": str(e)}

def send_sme_approval_email(
    sme_email: str,
    sme_name: str,
    app_name: str,
    session_name: str,
    doc_title: str,
    doc_type: str,
    version: int,
    change_summary: str,
    notes: Optional[str],
    review_url: str
) -> Dict[str, Any]:
    config = get_smtp_config()
    if not config["host"] or not config["user"]:
        return {
            "success": False,
            "error": "SMTP credentials are not configured. Please visit Settings to configure SMTP."
        }
        
    try:
        if config["port"] == 465:
            server = smtplib.SMTP_SSL(config["host"], config["port"], timeout=15)
        else:
            server = smtplib.SMTP(config["host"], config["port"], timeout=15)
            if config["use_tls"]:
                server.starttls()
                
        if config["user"] and config["password"]:
            server.login(config["user"], config["password"])
            
        msg = MIMEMultipart('alternative')
        msg['From'] = f"{config['from_name']} <{config['from_email']}>"
        msg['To'] = sme_email
        msg['Subject'] = f"[Action Required] Approval Requested: {doc_type} Revision (v{version}) - {app_name}"
        
        notes_html = f"<div style='background:#f1f5f9; padding:12px; border-left:4px solid #6366f1; margin:16px 0; border-radius:4px;'><strong>Author Notes:</strong> {notes}</div>" if notes else ""
        
        html_body = f"""
        <!DOCTYPE html>
        <html>
        <head>
          <style>
            body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; line-height: 1.6; color: #1e293b; background-color: #f8fafc; margin: 0; padding: 20px; }}
            .container {{ max-width: 600px; margin: 0 auto; background: #ffffff; border-radius: 12px; border: 1px solid #e2e8f0; overflow: hidden; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05); }}
            .header {{ background: linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%); color: #ffffff; padding: 24px; }}
            .header h1 {{ margin: 0; font-size: 20px; font-weight: 700; }}
            .content {{ padding: 24px; }}
            .meta-box {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin: 16px 0; }}
            .meta-row {{ display: flex; justify-content: space-between; margin-bottom: 8px; font-size: 14px; }}
            .btn {{ display: inline-block; background-color: #4f46e5; color: #ffffff !important; padding: 12px 28px; font-weight: 600; text-decoration: none; border-radius: 8px; margin-top: 16px; box-shadow: 0 2px 4px rgba(79, 70, 229, 0.3); }}
            .footer {{ background: #f1f5f9; padding: 16px 24px; font-size: 12px; color: #64748b; text-align: center; }}
          </style>
        </head>
        <body>
          <div class="container">
            <div class="header">
              <h1>SME Approval Request</h1>
              <p style="margin: 4px 0 0 0; opacity: 0.9; font-size: 14px;">Review updates to {doc_type} ({doc_title})</p>
            </div>
            <div class="content">
              <p>Dear <strong>{sme_name or 'Subject Matter Expert'}</strong>,</p>
              <p>A new revision (Version {version}) for the <strong>{doc_type}</strong> document in application <strong>{app_name}</strong> has been submitted and requires your technical review and sign-off.</p>
              
              <div class="meta-box">
                <p style="margin:0 0 8px 0; font-size: 13px;"><strong>Application:</strong> {app_name}</p>
                <p style="margin:0 0 8px 0; font-size: 13px;"><strong>Session:</strong> {session_name}</p>
                <p style="margin:0 0 8px 0; font-size: 13px;"><strong>Document Type:</strong> {doc_type}</p>
                <p style="margin:0; font-size: 13px;"><strong>Summary of Changes:</strong> <span style="color:#059669; font-weight:600;">{change_summary}</span></p>
              </div>

              {notes_html}

              <p>Please click below to inspect the side-by-side diff, view the video transcript context, and approve or request revisions:</p>
              
              <div style="text-align: center; margin: 24px 0;">
                <a href="{review_url}" class="btn" target="_blank">Review &amp; Approve Changes</a>
              </div>
              
              <p style="font-size: 12px; color: #64748b; margin-top: 24px;">Direct link: <br/><a href="{review_url}" style="color: #4f46e5; word-break: break-all;">{review_url}</a></p>
            </div>
            <div class="footer">
              This is an automated notification from LTSS Multimodal Documentation Tool.
            </div>
          </div>
        </body>
        </html>
        """
        
        text_body = (
            f"SME Approval Request\n\n"
            f"Dear {sme_name or 'Subject Matter Expert'},\n\n"
            f"A new revision (Version {version}) for the {doc_type} document in application '{app_name}' has been submitted for review.\n\n"
            f"Application: {app_name}\n"
            f"Session: {session_name}\n"
            f"Document: {doc_title} ({doc_type})\n"
            f"Summary of Changes: {change_summary}\n"
            f"Notes: {notes or 'None'}\n\n"
            f"Please review and approve the changes at:\n{review_url}\n\n"
            f"— LTSS Documentation System"
        )
        
        msg.attach(MIMEText(text_body, 'plain'))
        msg.attach(MIMEText(html_body, 'html'))
        
        server.send_message(msg)
        server.quit()
        return {"success": True, "message": f"Approval request sent to {sme_email}"}
    except Exception as e:
        return {"success": False, "error": str(e)}

def send_approval_status_notification(
    to_email: str,
    app_name: str,
    session_name: str,
    doc_type: str,
    status: str,
    sme_name: str,
    comments: Optional[str]
) -> Dict[str, Any]:
    config = get_smtp_config()
    if not config["host"] or not config["user"] or not to_email:
        return {"success": False, "error": "SMTP or recipient not configured."}
    
    try:
        if config["port"] == 465:
            server = smtplib.SMTP_SSL(config["host"], config["port"], timeout=15)
        else:
            server = smtplib.SMTP(config["host"], config["port"], timeout=15)
            if config["use_tls"]:
                server.starttls()
                
        if config["user"] and config["password"]:
            server.login(config["user"], config["password"])
            
        status_label = "Approved" if status == "approved" else "Changes Requested"
        status_color = "#059669" if status == "approved" else "#e11d48"
        
        msg = MIMEMultipart('alternative')
        msg['From'] = f"{config['from_name']} <{config['from_email']}>"
        msg['To'] = to_email
        msg['Subject'] = f"[{status_label}] {doc_type} Review Status Update - {app_name}"
        
        html_body = f"""
        <div style="font-family:sans-serif; max-width:600px; margin:auto; border:1px solid #e2e8f0; border-radius:8px; padding:24px;">
          <h2 style="color:{status_color}; margin-top:0;">{doc_type} Status: {status_label}</h2>
          <p>The Subject Matter Expert (<strong>{sme_name or 'SME'}</strong>) has reviewed the document for <strong>{app_name}</strong> - <em>{session_name}</em>.</p>
          <div style="background:#f8fafc; padding:12px; border-radius:6px; margin:16px 0;">
            <p style="margin:0 0 6px 0;"><strong>Decision:</strong> <span style="color:{status_color}; font-weight:bold;">{status_label}</span></p>
            <p style="margin:0;"><strong>SME Feedback / Comments:</strong> {comments or 'No additional comments provided.'}</p>
          </div>
          <p style="font-size:12px; color:#64748b;">LTSS Knowledge Base Automated Notification</p>
        </div>
        """
        msg.attach(MIMEText(html_body, 'html'))
        server.send_message(msg)
        server.quit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}
