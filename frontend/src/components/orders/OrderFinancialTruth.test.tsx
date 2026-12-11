import React from 'react'
import {afterEach,expect,it,vi} from 'vitest'
import { cleanup, screen } from '@testing-library/react'
import { renderWithCurrency as render } from '../../test/renderWithCurrency'
import {OrderDetailModal} from './OrderModals'
afterEach(cleanup)
const base={id:1,order_number:'Synthetic financial truth',status:'pending',items:[],revenue:30,estimated_cost:12.99,actual_cost:null,profit:null,margin_percent:null}
function show(changes={}) {
 render(<OrderDetailModal isOpen order={{...base,...changes}} onClose={vi.fn()} onSchedule={vi.fn()} onShip={vi.fn()} onCancel={vi.fn()} onDownloadInvoice={vi.fn()} onConfirmProduction={vi.fn()} STATUS_CLASSES={{}} canDo={()=>false}/> )
}
function row(label:string){return screen.getByText(label).parentElement!}
it('shows estimated cost and explains which costs are measured',()=>{
 show()
 expect(row('Estimated Cost')).toHaveTextContent('EUR 12.99')
 for(const label of ['Actual Cost','Profit','Margin'])expect(row(label)).toHaveTextContent('Not measured')
 expect(screen.getByText('Measured filament cost uses printer-reported filament use. ODIN does not measure labour, power or machine costs.')).toBeVisible()
})
it('preserves known zero cost profit and margin',()=>{
 show({actual_cost:0,profit:0,margin_percent:0})
 expect(row('Actual Cost')).toHaveTextContent('EUR 0.00')
 expect(row('Profit')).toHaveTextContent('EUR 0.00')
 expect(row('Margin')).toHaveTextContent('0%')
})
it('distinguishes a missing estimate from unmeasured actuals',()=>{
 show({estimated_cost:null,actual_cost:Infinity,profit:NaN,margin_percent:Infinity})
 expect(row('Estimated Cost')).toHaveTextContent('Unknown')
 for(const label of ['Actual Cost','Profit','Margin'])expect(row(label)).toHaveTextContent('Not measured')
})
it('labels BOM estimates separately from unmeasured actuals',()=>{
 show({estimated_cogs:21,estimated_profit:-1.5,estimated_margin_percent:-5})
 expect(row('Estimated COGS (BOM)')).toHaveTextContent('EUR 21.00')
 expect(row('Est. Profit')).toHaveTextContent('EUR -1.50')
 expect(row('Est. Margin')).toHaveTextContent('-5%')
 for(const label of ['Actual Cost','Profit','Margin'])expect(row(label)).toHaveTextContent('Not measured')
})
it('shows unknown estimates when the BOM cost is incomplete',()=>{
 show({estimated_cogs:null,estimated_profit:null,estimated_margin_percent:null})
 for(const label of ['Estimated COGS (BOM)','Est. Profit','Est. Margin'])expect(row(label)).toHaveTextContent('Unknown')
})
