import type {
  IDataObject, IHookFunctions, IHttpRequestOptions, ILoadOptionsFunctions, INodeType, INodeTypeDescription,
  IWebhookFunctions, IWebhookResponseData,
} from 'n8n-workflow';
import { OdinClient } from '../../src/odin.ts';
import { checkSubscription, createSubscription, deleteSubscription, eventOptions, rawDeliveryBody, receiveDelivery } from '../../src/trigger.ts';
import type { Subscription } from '../../src/trigger.ts';

async function client(context: IHookFunctions | ILoadOptionsFunctions) {
  const credentials = await context.getCredentials('odinApi');
  return new OdinClient(credentials.baseUrl as string, credentials.apiToken as string, async (url, init) => {
    const response = await context.helpers.httpRequest({
      url: String(url), method: init?.method as IHttpRequestOptions['method'],
      headers: Object.fromEntries(new Headers(init?.headers)),
      body: typeof init?.body === 'string' ? init.body : undefined,
      encoding: 'text',
      returnFullResponse: true, ignoreHttpStatusErrors: true, disableFollowRedirect: true,
    });
    const body = typeof response.body === 'string' ? response.body : JSON.stringify(response.body);
    const empty = [204, 205, 304].includes(response.statusCode);
    return new Response(empty ? null : body, { status: response.statusCode });
  });
}

function subscription(context: IHookFunctions | IWebhookFunctions): Subscription {
  return context.getWorkflowStaticData('node') as Subscription;
}

function callbackUrl(context: IHookFunctions | IWebhookFunctions) {
  const url = context.getNodeWebhookUrl('default');
  if (!url) throw new Error('n8n could not create a webhook address for this workflow.');
  return url;
}

export class OdinTrigger implements INodeType {
  description: INodeTypeDescription = {
    displayName: 'ODIN Trigger', name: 'odinTrigger', icon: 'file:odin.svg', group: ['trigger'],
    version: 1, description: 'Start a workflow when ODIN sends a farm event',
    defaults: { name: 'ODIN Trigger' }, inputs: [], outputs: ['main'],
    credentials: [{ name: 'odinApi', required: true }],
    webhooks: [{ name: 'default', httpMethod: 'POST', responseMode: 'onReceived', path: 'odin' }],
    properties: [
      {
        displayName: 'Events', name: 'events', type: 'multiOptions', default: [], required: true,
        typeOptions: { loadOptionsMethod: 'loadEvents' }, description: 'Choose the farm events that start this workflow',
      },
      {
        displayName: 'Hook Name', name: 'name', type: 'string', default: '',
        description: 'Optional name shown in ODIN under Automation hooks',
      },
    ],
  };

  methods = {
    loadOptions: {
      async loadEvents(this: ILoadOptionsFunctions) {
        return eventOptions(await client(this));
      },
    },
  };

  webhookMethods = {
    default: {
      async checkExists(this: IHookFunctions) {
        return checkSubscription(await client(this), subscription(this), callbackUrl(this), this.getNodeParameter('events') as string[]);
      },
      async create(this: IHookFunctions) {
        return createSubscription(await client(this), subscription(this), callbackUrl(this),
          this.getNodeParameter('events') as string[], this.getNodeParameter('name') as string, this.getMode() === 'manual');
      },
      async delete(this: IHookFunctions) {
        return deleteSubscription(() => client(this), subscription(this), callbackUrl(this));
      },
    },
  };

  async webhook(this: IWebhookFunctions): Promise<IWebhookResponseData> {
    const request = this.getRequestObject();
    const state = subscription(this);
    const legacyTest = Boolean(state.subscription || state.testSubscription) && this.getMode() === 'manual';
    const result = receiveDelivery(state, callbackUrl(this), request.query.registration, request.headers['x-odin-signature'],
      await rawDeliveryBody(request), Math.floor(Date.now() / 1000), legacyTest);
    if (result.status !== 200) {
      this.getResponseObject().status(result.status).end();
      return { noWebhookResponse: true };
    }
    return { workflowData: [[{ json: result.item as IDataObject }]] };
  }
}
