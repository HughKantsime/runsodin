/** PowerShell for the Microsoft 365 administrator. Only safe values are filled in. */
export function microsoftMailCommands(clientId: string, mailbox: string) {
  const app = /^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(clientId) ? clientId : '<application ID>'
  const address = /^[a-z0-9_+.][a-z0-9_.+-]*@[a-z0-9.-]+$/i.test(mailbox) ? mailbox : '<mailbox>'
  return {
    register: `New-ServicePrincipal -AppId ${app} -ObjectId <object ID from Enterprise applications>`,
    grant: `Add-MailboxPermission -Identity ${address} -User <service principal ID> -AccessRights FullAccess`,
    allow: `Set-CASMailbox -Identity ${address} -SmtpClientAuthenticationDisabled $false`,
  }
}
