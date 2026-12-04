import type {
  IDataObject, IHookFunctions, ILoadOptionsFunctions, INodeType, INodeTypeDescription,
  IWebhookFunctions, IWebhookResponseData,
} from 'n8n-workflow';
import { OdinClient } from '../../src/odin.ts';
import { checkSubscription, createSubscription, deleteSubscription, eventOptions, rawDeliveryBody, receiveDelivery } from '../../src/trigger.ts';
import type { Subscription } from '../../src/trigger.ts';

async function client(context: IHookFunctions | ILoadOptionsFunctions) {
  const credentials = await context.getCredentials('odinApi');
  return new OdinClient(credentials.baseUrl as string, credentials.apiToken as string);
}

function subscription(context: IHookFunctions | IWebhookFunctions): Subscription {
  const data = context.getWorkflowStaticData('node');
  const key = context.getMode() === 'manual' ? 'testSubscription' : 'subscription';
  data[key] ??= {};
  return data[key] as Subscription;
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
        return checkSubscription(await client(this), subscription(this), this.getNodeParameter('events') as string[]);
      },
      async create(this: IHookFunctions) {
        const callback = this.getNodeWebhookUrl('default');
        if (!callback) throw new Error('n8n could not create a webhook address for this workflow.');
        return createSubscription(await client(this), subscription(this), callback,
          this.getNodeParameter('events') as string[], this.getNodeParameter('name') as string);
      },
      async delete(this: IHookFunctions) {
        return deleteSubscription(await client(this), subscription(this));
      },
    },
  };

  async webhook(this: IWebhookFunctions): Promise<IWebhookResponseData> {
    const request = this.getRequestObject();
    const result = receiveDelivery(subscription(this), request.query.registration,
      request.headers['x-odin-signature'], await rawDeliveryBody(request), Math.floor(Date.now() / 1000));
    this.getResponseObject().status(result.status).end();
    if (result.status !== 200) return { noWebhookResponse: true };
    return { noWebhookResponse: true, workflowData: [[{ json: result.item as IDataObject }]] };
  }
}
