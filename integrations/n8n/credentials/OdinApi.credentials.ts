import type { IAuthenticateGeneric, ICredentialTestRequest, ICredentialType, INodeProperties } from 'n8n-workflow';

export class OdinApi implements ICredentialType {
  name = 'odinApi';
  displayName = 'ODIN API';
  properties: INodeProperties[] = [
    {
      displayName: 'ODIN Address', name: 'baseUrl', type: 'string', default: '',
      placeholder: 'https://odin.example.com', required: true,
    },
    {
      displayName: 'API Token', name: 'apiToken', type: 'string', default: '',
      typeOptions: { password: true }, required: true,
    },
  ];

  authenticate: IAuthenticateGeneric = {
    type: 'generic',
    properties: { headers: { 'X-API-Key': '={{$credentials.apiToken}}' } },
  };

  test: ICredentialTestRequest = {
    request: {
      baseURL: '={{$credentials.baseUrl.trim().replace(/\\/+$/, "").replace(/\\/api$/, "") + "/api"}}',
      url: '/auth/me',
      method: 'GET',
      disableFollowRedirect: true,
    },
  };
}
