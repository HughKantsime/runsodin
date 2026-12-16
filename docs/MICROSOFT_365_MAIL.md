# Send email through Microsoft 365

On Pro, Education and Enterprise, a platform administrator can choose **Microsoft 365** under **Settings → Notifications → Email Notifications (SMTP)**. This uses one mailbox for alerts, account emails and reports. We have not tried this with a real Microsoft 365 account yet.

Allow outbound HTTPS to `login.microsoftonline.com` on port 443 for sign-in and SMTP with STARTTLS to `smtp.office365.com` on port 587 for delivery. This option is unavailable in ITAR mode. Microsoft’s security defaults block SMTP. Ask your administrator whether your organization allows it.

1. Register an app in Microsoft Entra. Under **Office 365 Exchange Online**, add the **SMTP.SendAsApp** application permission and grant admin consent. Create a client secret and copy its value while it is visible.
2. In Exchange Online PowerShell, register the app. Use the object ID from **Enterprise applications**, which differs from the app registration’s object ID.

   ```powershell
   New-ServicePrincipal -AppId <application ID> -ObjectId <object ID from Enterprise applications>
   ```

3. Give the service principal access to the sending mailbox. Use the identity of the Exchange service principal you just created.

   ```powershell
   Add-MailboxPermission -Identity <mailbox> -User <service principal ID> -AccessRights FullAccess
   ```

4. Allow SMTP for that mailbox.

   ```powershell
   Set-CASMailbox -Identity <mailbox> -SmtpClientAuthenticationDisabled $false
   ```

Enter the directory ID or tenant domain, application ID, client secret value and mailbox in ODIN. Leave **From address** blank to use the mailbox. A different address needs **Send As** permission. Choose **Save SMTP**, then **Send Test Email**. Acceptance by the mail server does not guarantee arrival in the inbox.

Before the secret expires, create a replacement in Entra, save its value in ODIN and test it. Leaving the secret blank keeps the saved value only for the same tenant and application. Switching sign-in methods removes the previous credential.

Microsoft 365 always checks the mail server's certificate using the system's trusted certificates.

## Password sign-in and certificates

For **Username and password** with STARTTLS, new settings check the mail server's certificate by default. Existing settings stay unchanged. If you see a notice in **Settings → Notifications**, turn on **Check the mail server's certificate (recommended)**. Use the name on the certificate for **SMTP Host**.

If your mail server uses its own certificate, ask whoever runs it for the public certificate of the authority that issued it. Paste it into **Certificate authority certificate (PEM)**, including the begin and end lines. Never paste a private key. Clear the field to trust only the system's certificates.

Choose **Save SMTP**, then **Send Test Email**. If the check fails, ODIN stops before sending the password or message. Ask the mail administrator to renew an expired certificate or confirm the server name and issuer.
