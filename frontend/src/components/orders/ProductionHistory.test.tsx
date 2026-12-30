import {cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import {afterEach,beforeEach,it,expect,vi} from 'vitest'
import {canDo,getCurrentUser} from '../../permissions'
vi.mock('../../permissions',()=>({canDo:vi.fn(),getCurrentUser:vi.fn(()=>({role:'admin',group_id:1}))}))
import {square} from '../../api/square'
vi.mock('../../api/square',()=>({square:{status:vi.fn()}}))
import ProductionHistory from './ProductionHistory'
import {production, productionHistory} from '../../api/production'
vi.mock('../../api/production',()=>({production:{state:vi.fn(),inspect:vi.fn(),recipe:vi.fn()},productionHistory:{read:vi.fn(),check:vi.fn(),send:vi.fn(),review:vi.fn(),settle:vi.fn()}}))
const receipt={id:'a'.repeat(32),recipe_id:'recipe',job_id:2,recipe_name:'Test minis',occurred_at:'2026-10-20T12:00:00Z',stock_status:'prepared',outputs:[{product_id:101,product_name:'Mini',kind:'main' as const,expected:5,accepted:4,rejected:1}]}
const addition={id:'addition1',receipt_id:receipt.id,state:'unknown' as const,attempts:1}
const page={receipts:[receipt],additions:[addition],next_offset:null}
async function open(operator=true,admin=false){render(<ProductionHistory operator={operator} admin={admin}/>);fireEvent.click(screen.getByRole('button',{name:'Inspection history and Square recovery'}));await screen.findByText('Test minis · job 2')}
beforeEach(()=>{vi.resetAllMocks();vi.mocked(productionHistory.read).mockResolvedValue(page)})
afterEach(cleanup)
it('stays quiet while closed',()=>{render(<ProductionHistory operator/>);expect(productionHistory.read).not.toHaveBeenCalled();expect(productionHistory.check).not.toHaveBeenCalled()})
it('reconciles exact history and removes action after confirmation',async()=>{
 await open();expect(productionHistory.check).not.toHaveBeenCalled();vi.mocked(productionHistory.check).mockResolvedValue({id:addition.id,state:'confirmed',attempts:1,readiness:'confirmed',message:'Exact history matches. No stock was sent.',square_writes_enabled:false,retry_allowed:false})
 fireEvent.click(screen.getByRole('button',{name:'Check Square history'}));await screen.findByText('Exact history matches. No stock was sent.');expect(screen.queryByRole('button',{name:'Check Square history'})).not.toBeInTheDocument();expect(screen.getByText(/Square: Confirmed/)).toBeVisible()
})
it('blocked check retains uncertain status and shows actionable reason',async()=>{
 await open();vi.mocked(productionHistory.check).mockResolvedValue({id:addition.id,state:'unknown',attempts:1,readiness:'blocked',message:'Square account changed. Do not retarget.',square_writes_enabled:false,retry_allowed:false});fireEvent.click(screen.getByRole('button',{name:'Check Square history'}));await screen.findByText('Square account changed. Do not retarget.');expect(screen.getByText(/Square: Unknown outcome/)).toBeVisible();expect(screen.queryByRole('button',{name:/send|retry/i})).not.toBeInTheDocument()
})
it('search and paging retain applied criteria while form edited',async()=>{
 await open();vi.mocked(productionHistory.read).mockResolvedValue({...page,next_offset:25});fireEvent.change(screen.getByLabelText('Search inspections'),{target:{value:'mini'}});fireEvent.change(screen.getByLabelText('Square addition status'),{target:{value:'unknown'}});fireEvent.click(screen.getByRole('button',{name:'Search or reload history'}));await screen.findByRole('button',{name:'Load older inspections'});fireEvent.change(screen.getByLabelText('Search inspections'),{target:{value:'unsaved'}});vi.mocked(productionHistory.read).mockResolvedValue({receipts:[],additions:[],next_offset:null});fireEvent.click(screen.getByRole('button',{name:'Load older inspections'}));await waitFor(()=>expect(productionHistory.read).toHaveBeenLastCalledWith(25,'mini','unknown'))
})
it('viewer reads without external-check controls',async()=>{await open(false);expect(screen.queryByRole('button',{name:'Check Square history'})).not.toBeInTheDocument();expect(productionHistory.check).not.toHaveBeenCalled()})
it('network error is not a completion claim',async()=>{await open();vi.mocked(productionHistory.check).mockRejectedValue(new Error('Read unavailable'));fireEvent.click(screen.getByRole('button',{name:'Check Square history'}));await screen.findByRole('alert');expect(screen.getByText(/Square: Unknown outcome/)).toBeVisible()})

it('parent refresh reloads open history without polling or resetting search',async()=>{
 const rendered=render(<ProductionHistory operator refreshKey={0}/>);fireEvent.click(screen.getByRole('button',{name:'Inspection history and Square recovery'}));await screen.findByText('Test minis · job 2');expect(productionHistory.read).toHaveBeenCalledTimes(1)
 rendered.rerender(<ProductionHistory operator refreshKey={1}/>);await waitFor(()=>expect(productionHistory.read).toHaveBeenCalledTimes(2));expect(productionHistory.check).not.toHaveBeenCalled()
})


it('hides Send while either activation key is off',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,state:'prepared',attempts:0}],square_writes_enabled:false})
 await open();expect(screen.queryByRole('button',{name:/^Send$/})).not.toBeInTheDocument()
})
it('hides Send for viewers even when activated',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,state:'prepared',attempts:0}],square_writes_enabled:true})
 await open(false);expect(screen.queryByRole('button',{name:/^Send$/})).not.toBeInTheDocument()
})
it('checks then confirms product quantity location and current count before one send',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,state:'prepared',attempts:0}],square_writes_enabled:true})
 vi.mocked(productionHistory.check).mockResolvedValue({id:addition.id,state:'prepared',attempts:0,readiness:'checks_passed',message:'Checks passed',square_writes_enabled:true,retry_allowed:false,preview:[{product:'Mini',quantity:'4',location:'Shop',location_id:'L1',current_count:'300'}]})
 vi.mocked(productionHistory.send).mockResolvedValue({id:addition.id,state:'confirmed',attempts:1,readiness:'confirmed',message:'Square acknowledged this addition.',square_writes_enabled:false,retry_allowed:false})
 await open();fireEvent.click(screen.getByRole('button',{name:/^Send$/}));await screen.findByRole('dialog',{name:'Confirm Square stock addition'})
 expect(screen.getByText('Mini: send 4 to Shop (L1). Current Square count: 300.')).toBeVisible();expect(productionHistory.send).not.toHaveBeenCalled()
 fireEvent.click(screen.getByRole('button',{name:'Confirm send'}));await screen.findByText('Square acknowledged this addition.');expect(productionHistory.send).toHaveBeenCalledExactlyOnceWith(addition.id);expect(screen.queryByRole('button',{name:/^Send$/})).not.toBeInTheDocument()
})
it('cancel closes confirmation without sending',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,state:'prepared',attempts:0}],square_writes_enabled:true})
 vi.mocked(productionHistory.check).mockResolvedValue({id:addition.id,state:'prepared',attempts:0,readiness:'checks_passed',message:'Checks passed',square_writes_enabled:true,retry_allowed:false,preview:[{product:'Mini',quantity:'4',location:'Shop',location_id:'L1',current_count:'300'}]})
 await open();fireEvent.click(screen.getByRole('button',{name:/^Send$/}));await screen.findByRole('dialog');fireEvent.click(screen.getByRole('button',{name:'Cancel'}));expect(productionHistory.send).not.toHaveBeenCalled();expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('blocked preflight displays the reason and opens no confirmation',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,state:'prepared',attempts:0}],square_writes_enabled:true})
 vi.mocked(productionHistory.check).mockResolvedValue({id:addition.id,state:'prepared',attempts:0,readiness:'blocked',message:'baseline_review',square_writes_enabled:false,retry_allowed:false})
 await open();fireEvent.click(screen.getByRole('button',{name:/^Send$/}));await screen.findByText(waiting)
 expect(screen.queryByText(/baseline_review/)).toBeNull()
 expect(screen.getByText('An administrator has to review it.')).toBeVisible()
 expect(screen.queryByRole('button',{name:'Review'})).toBeNull()
 expect(screen.queryByRole('dialog')).not.toBeInTheDocument();expect(productionHistory.send).not.toHaveBeenCalled()
})
it('withdrawn and baseline-only receipts remain visible without send controls',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,state:'withdrawn_baseline',attempts:0}],square_writes_enabled:true})
 await open();expect(screen.getByText(/Square: Withdrawn into starting count/)).toBeVisible();expect(screen.queryByRole('button',{name:/^Send$/})).not.toBeInTheDocument();expect(productionHistory.check).not.toHaveBeenCalled()
})

it('shows each frozen mixed-output disposition',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({...page,receipts:[{...receipt,outputs:[{...receipt.outputs[0],disposition:'in_baseline',send_quantity:0},{...receipt.outputs[0],kind:'flush',accepted:1,rejected:1,disposition:'send',send_quantity:1}]}]})
 await open();expect(screen.getByText(/Mini \(main\).*Counted in starting count/)).toBeVisible();expect(screen.getByText(/Mini \(flush\).*1 to send/)).toBeVisible()
})
it('labels an outside-print receipt with its physical ID and attested source',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({...page,receipts:[{...receipt,job_id:undefined,print_job_id:120}]})
 render(<ProductionHistory operator/>);fireEvent.click(screen.getByRole('button',{name:'Inspection history and Square recovery'}))
 await screen.findByText('Test minis · Owner-attested outside print 120')
 expect(screen.queryByText(/job undefined/)).not.toBeInTheDocument()
})

it.each([true,false])('records only missed pieces with confirmation (create revision %s)',async(create)=>{
 const base={id:receipt.recipe_id,name:'Mini plate',qualified:true,reference_job_id:1,materials:'PLA',outputs:receipt.outputs}
 const flush={product_id:102,kind:'flush' as const,expected:2,product_name:'Charm'}
 const revision={...base,id:'revised',extends_recipe_id:base.id,outputs:[...base.outputs,flush]}
 vi.mocked(production.state).mockResolvedValue({recipes:create?[base]:[base,revision],receipts:[],additions:[],next_offset:null,square_writes_enabled:false})
 vi.mocked(productionHistory.read).mockResolvedValue({...page,receipts:[{...receipt,counted_by:'Avery',note:'First tray'}]})
 render(<ProductionHistory operator admin={create} products={[{id:102,name:'Charm'}]}/>)
 fireEvent.click(screen.getByRole('button',{name:'Inspection history and Square recovery'}))
 await screen.findByText('Counted by Avery')
 expect(screen.getByText('Note: First tray')).toBeVisible()
 fireEvent.click(screen.getByRole('button',{name:'Add pieces missed at inspection'}))
 if(create){
   fireEvent.change(await screen.findByLabelText('Product'),{target:{value:'102'}})
   fireEvent.change(screen.getByLabelText('Expected pieces'),{target:{value:'2'}})
   fireEvent.click(screen.getByLabelText(/I verified the added pieces/))
   vi.mocked(production.recipe).mockResolvedValue(revision)
   fireEvent.click(screen.getByRole('button',{name:'Save extended recipe'}))
   await waitFor(()=>expect(production.recipe).toHaveBeenCalledWith(expect.objectContaining({extends_recipe_id:base.id,reference_job_id:1,
     outputs:[{product_id:101,kind:'main',expected:5},{product_id:102,kind:'flush',expected:2}]})))
 }
 fireEvent.change(await screen.findByLabelText('Accepted pieces'),{target:{value:'0'}})
 fireEvent.change(screen.getByLabelText('Rejected pieces'),{target:{value:'2'}})
 fireEvent.change(screen.getByLabelText('Counted by'),{target:{value:'Jo'}})
 fireEvent.change(screen.getByLabelText('Note'),{target:{value:'Second tray'}})
 const submit=screen.getByRole('button',{name:'Record additional pieces'})
 fireEvent.click(submit)
 expect(production.inspect).not.toHaveBeenCalled()
 fireEvent.click(screen.getByLabelText(/I inspected these pieces/))
 fireEvent.click(submit)
 await waitFor(()=>expect(production.inspect).toHaveBeenCalledWith({recipe_id:revision.id,job_id:2,supplement_of:receipt.id,inspection_confirmed:true,
   not_already_added_confirmed:true,counted_by:'Jo',note:'Second tray',square_revision:null,outputs:[{product_id:102,kind:'flush',accepted:0,rejected:2}]}))
 expect(productionHistory.send).not.toHaveBeenCalled()
})

it('hides missed-piece entry for recipes without a dispatched reference and jobs already supplemented',async()=>{
 for (const flag of [{can_supplement:false},{has_supplement:true}]) {
   vi.mocked(productionHistory.read).mockResolvedValue({...page,receipts:[{...receipt,...flag}]})
   await open()
   expect(screen.queryByRole('button',{name:'Add pieces missed at inspection'})).not.toBeInTheDocument()
   cleanup()
 }
})

it('shows a component search result with its count and note',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue({receipts:[{
   ...receipt,id:'component1',recipe_id:null,recipe_name:'Handle model',stock_status:'components_only',outputs:[],
   unit_description:'Handle',accepted:3,rejected:1,counted_by:'Alex',note:'Shelf C'
 }],additions:[],next_offset:null})
 render(<ProductionHistory operator/>)
 fireEvent.click(screen.getByRole('button',{name:'Inspection history and Square recovery'}))
 await screen.findByText('Handle model · job 2')
 expect(screen.getByText('Component inspection · Handle: 3 accepted, 1 rejected')).toBeVisible()
 expect(screen.getByText('Counted by Alex')).toBeVisible()
 expect(screen.getByText('Note: Shelf C')).toBeVisible()
 expect(screen.queryByText(/No linked addition/)).not.toBeInTheDocument()
})

const manualReview = {
 id:addition.id, state:'unknown' as const, attempts:1, readiness:'manual_review' as const, message:'Review Square history.',
 items:[{product:'Mini',quantity:4,location:'Shop',location_id:'L1'}],settlement_available:true,
 square_writes_enabled:false,retry_allowed:false as const,
}
it.each([
 [true,true,'manual_review',true,true], [false,true,'manual_review',true,false], [true,false,'manual_review',true,false],
 [true,true,'blocked',true,false], [true,true,'manual_review',false,false],
] as const)('shows settlement only after an eligible check (%s, %s, %s, %s)',async(admin,allowed,readiness,available,visible)=>{
 vi.mocked(canDo).mockReturnValue(allowed)
 vi.mocked(productionHistory.check).mockResolvedValue({...manualReview,readiness,settlement_available:available})
 await open(true,admin)
 expect(screen.queryByRole('button',{name:'Settle'})).toBeNull()
 fireEvent.click(screen.getByRole('button',{name:'Check Square history'}))
 await screen.findByText(manualReview.message)
 expect(Boolean(screen.queryByRole('button',{name:'Settle'}))).toBe(visible)
})

it.each([
 ['applied','Square has it','Settled: Square has it'],
 ['not_applied','Square does not have it','Settled: not in Square; add units in Square by hand'],
] as const)('records %s only after the administrator chooses, explains and attests',async(outcome,choice,label)=>{
 vi.mocked(canDo).mockReturnValue(true)
 vi.mocked(productionHistory.check).mockResolvedValue(manualReview)
 const state=outcome==='applied'?'settled_applied':'settled_not_applied'
 const attribution={settled_by:'Mika',settled_at:'2026-11-04T10:00:00Z'}
 vi.mocked(productionHistory.settle).mockResolvedValue({...manualReview,...attribution,state,readiness:state,message:'Your statement was recorded.'})
 await open(true,true)
 fireEvent.click(screen.getByRole('button',{name:'Check Square history'}))
 fireEvent.click(await screen.findByRole('button',{name:'Settle'}))
 expect(screen.getByRole('dialog',{name:'Settle Square stock addition'})).toBeVisible()
 expect(screen.getByText('4 × Mini at Shop (L1)')).toBeVisible()
 expect(screen.getByText(/Your statement is a record, not a verification/)).toBeVisible()
 fireEvent.click(screen.getByLabelText(choice))
 if(outcome==='not_applied'){
   expect(screen.getByText('Add 4 × Mini at Shop in Square yourself.')).toBeVisible()
   expect(screen.getByText(/print-next no longer counts them as pending/i)).toBeVisible()
 }
 fireEvent.change(screen.getByLabelText('Note'),{target:{value:'Saw the item history'}})
 const submit=screen.getByRole('button',{name:'Record statement'})
 expect(submit).toBeDisabled()
 fireEvent.click(screen.getByLabelText("I looked at this item's history in Square"))
 fireEvent.click(submit)
 await screen.findByText('Your statement was recorded.')
 expect(productionHistory.settle).toHaveBeenCalledExactlyOnceWith(addition.id,{outcome,note:'Saw the item history',attested:true})
 expect(screen.getByText(`Square: ${label} (by Mika, ${new Date(attribution.settled_at).toLocaleString()}) · attempts 1`)).toBeVisible()
 if(outcome==='not_applied') expect(screen.getByText('Add 4 × Mini at Shop in Square yourself.')).toBeVisible()
 expect(screen.queryByRole('button',{name:'Check Square history'})).toBeNull()
 expect(productionHistory.send).not.toHaveBeenCalled()
 cleanup()
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,...attribution,state}]})
 await open()
 fireEvent.change(screen.getByLabelText('Square addition status'),{target:{value:'settled'}})
 fireEvent.click(screen.getByRole('button',{name:'Search or reload history'}))
 await waitFor(()=>expect(productionHistory.read).toHaveBeenLastCalledWith(0,'','settled'))
 expect(screen.getByText(`Square: ${label} (by Mika, ${new Date(attribution.settled_at).toLocaleString()}) · attempts 1`)).toBeVisible()
 expect(screen.queryByRole('button',{name:'Settle'})).toBeNull()
})

it('shows a refused settlement and reloads when the new check confirmed it',async()=>{
 vi.mocked(canDo).mockReturnValue(true)
 vi.mocked(productionHistory.check).mockResolvedValue(manualReview)
 vi.mocked(productionHistory.settle).mockRejectedValue(new Error('Square now confirms this addition. Nothing to settle.'))
 await open(true,true)
 fireEvent.click(screen.getByRole('button',{name:'Check Square history'}))
 fireEvent.click(await screen.findByRole('button',{name:'Settle'}))
 fireEvent.click(screen.getByLabelText('Square has it'))
 fireEvent.change(screen.getByLabelText('Note'),{target:{value:'Reviewed'}})
 fireEvent.click(screen.getByLabelText("I looked at this item's history in Square"))
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,state:'confirmed'}]})
 fireEvent.click(screen.getByRole('button',{name:'Record statement'}))
 expect(await screen.findByRole('alert')).toHaveTextContent('Square now confirms this addition.')
 expect(screen.getByText(/Square: Confirmed/)).toBeVisible()
 expect(screen.queryByRole('button',{name:'Settle'})).toBeNull()
})

it.each(['classic','foundry','fjord'])('opens the settlement sheet at phone width in %s',async family=>{
 vi.stubGlobal('matchMedia',(query:string)=>({matches:query==='(max-width: 639px)'}))
 document.documentElement.dataset.themeFamily=family
 try {
   vi.mocked(canDo).mockReturnValue(true)
   vi.mocked(productionHistory.check).mockResolvedValue(manualReview)
   await open(true,true)
   fireEvent.click(screen.getByRole('button',{name:'Check Square history'}))
   fireEvent.click(await screen.findByRole('button',{name:'Settle'}))
   const sheet=screen.getByRole('dialog',{name:'Settle Square stock addition'}).firstElementChild
   expect(sheet).toHaveClass('h-full','max-w-none')
   expect(sheet?.getAttribute('data-foundry-ui')).toBe(family==='foundry'?'modal':null)
   fireEvent.click(screen.getByRole('button',{name:'Cancel'}))
   expect(productionHistory.settle).not.toHaveBeenCalled()
 } finally {
   cleanup()
   delete document.documentElement.dataset.themeFamily
   vi.unstubAllGlobals()
 }
})

it('withdraws the settlement action if a later history check fails',async()=>{
 vi.mocked(canDo).mockReturnValue(true)
 vi.mocked(productionHistory.check).mockResolvedValueOnce(manualReview).mockRejectedValueOnce(new Error('Square is unavailable.'))
 await open(true,true)
 fireEvent.click(screen.getByRole('button',{name:'Check Square history'}))
 expect(await screen.findByRole('button',{name:'Settle'})).toBeVisible()
 fireEvent.click(screen.getByRole('button',{name:'Check Square history'}))
 expect(await screen.findByRole('alert')).toHaveTextContent('Square is unavailable.')
 expect(screen.getByText(/Square: Unknown outcome/)).toBeVisible()
 expect(screen.queryByRole('button',{name:'Settle'})).toBeNull()
})

it('refreshes under the active filter so a settled row leaves Unknown outcome',async()=>{
 vi.mocked(canDo).mockReturnValue(true)
 vi.mocked(productionHistory.check).mockResolvedValue(manualReview)
 vi.mocked(productionHistory.settle).mockResolvedValue({
   ...manualReview, settled_by:'Mika', settled_at:'2026-11-04T10:00:00Z',
   state:'settled_not_applied', readiness:'settled_not_applied', message:'Your statement was recorded.',
 })
 await open(true,true)
 fireEvent.change(screen.getByLabelText('Square addition status'),{target:{value:'unknown'}})
 fireEvent.click(screen.getByRole('button',{name:'Search or reload history'}))
 await waitFor(()=>{
   expect(productionHistory.read).toHaveBeenLastCalledWith(0,'','unknown')
   expect(screen.getByRole('button',{name:'Check Square history'})).toBeEnabled()
 })
 fireEvent.click(screen.getByRole('button',{name:'Check Square history'}))
 fireEvent.click(await screen.findByRole('button',{name:'Settle'}))
 fireEvent.click(screen.getByLabelText('Square does not have it'))
 fireEvent.change(screen.getByLabelText('Note'),{target:{value:'Not in Square'}})
 fireEvent.click(screen.getByLabelText("I looked at this item's history in Square"))
 vi.mocked(productionHistory.read).mockResolvedValue({receipts:[],additions:[],next_offset:null})
 fireEvent.click(screen.getByRole('button',{name:'Record statement'}))
 await screen.findByText('Your statement was recorded.')
 expect(productionHistory.read).toHaveBeenLastCalledWith(0,'','unknown')
 expect(screen.queryByText('Test minis · job 2')).not.toBeInTheDocument()
 expect(screen.getByText('Add 4 × Mini at Shop in Square yourself.')).toBeVisible()
})

const waiting = 'Waiting for a starting-count review. The starting count of a product in this addition was set or changed after these pieces were recorded.'
const blocked = {id:addition.id,state:'prepared' as const,attempts:0,readiness:'blocked' as const,
 message:'baseline_review',square_writes_enabled:true,retry_allowed:false as const}
const preparedPage = {...page,additions:[{...addition,state:'prepared' as const,attempts:0}],square_writes_enabled:true}
const status = {connected:true,revision:'first',mappings:[{product_id:101,location_id:'L',variation_id:'V',
 item_name:'Mini',variation_name:'Standard',stock_baseline:{at:'2026-10-20T12:00:00Z',version:'v',quantity:35,attested_by:3}}]}

async function checkBlockedAddition(admin=true) {
 vi.mocked(canDo).mockImplementation(action=>action==='products.square_manage')
 vi.mocked(productionHistory.read).mockResolvedValue(preparedPage)
 vi.mocked(productionHistory.check).mockResolvedValue(blocked)
 await open(true,admin)
 fireEvent.click(screen.getByRole('button',{name:'Check saved destination'}))
 expect(await screen.findByText(waiting)).toBeVisible()
}

async function openReview() {
 vi.mocked(square.status).mockResolvedValueOnce(status).mockResolvedValue({...status,revision:'fresh'})
 await checkBlockedAddition()
 const review=screen.getByRole('button',{name:'Review'})
 review.focus()
 fireEvent.click(review)
 const dialog=within(screen.getByRole('dialog',{name:'Were these pieces already in the starting count?'}))
 expect(await dialog.findByText(/Starting count: 35, set .*2026/)).toBeVisible()
 expect(dialog.getByText(/Mini.*4 accepted, 1 rejected/)).toBeVisible()
 return dialog
}

it('requires an administrator even when the operator can manage Square',async()=>{
 vi.mocked(getCurrentUser).mockReturnValue({role:'operator',username:'operator',group_id:1})
 await checkBlockedAddition(false)
 expect(screen.getByText('An administrator has to review it.')).toBeVisible()
 expect(screen.queryByRole('button',{name:'Review'})).toBeNull()
})

it('returns focus to Review on Cancel',async()=>{
 const dialog=await openReview()
 fireEvent.click(dialog.getByRole('button',{name:'Cancel'}))
 expect(screen.getByRole('button',{name:'Review'})).toHaveFocus()
 expect(productionHistory.review).not.toHaveBeenCalled()
})

it.each([new Error(''),'offline'])('shows a fallback when the initial status read rejects with %s',async failure=>{
 vi.mocked(square.status).mockRejectedValueOnce(failure)
 await checkBlockedAddition()
 fireEvent.click(screen.getByRole('button',{name:'Review'}))
 const dialog=within(screen.getByRole('dialog'))
 expect(await dialog.findByRole('alert')).toHaveTextContent('Request failed. Please try again.')
 expect(dialog.queryByRole('status')).toBeNull()
})

it.each([
 ['not_counted','Not counted. Keep this addition so it can be sent to Square.','Keep to send'],
 ['counted','Already counted. Withdraw this addition. It will never be sent, and this cannot be undone.','Withdraw'],
] as const)('reviews a blocked addition once with %s and the latest revision',async(answer,label,button)=>{
 const dialog=await openReview()
 expect(dialog.getAllByRole('radio').every(input=>!input.matches(':checked'))).toBe(true)
 expect(dialog.getByRole('button',{name:'Keep to send'})).toBeDisabled()
 expect(square.status).toHaveBeenCalledTimes(1)
 fireEvent.click(dialog.getByLabelText(label))
 const state=answer==='counted'?'withdrawn_baseline':'prepared'
 vi.mocked(productionHistory.review).mockResolvedValue({...blocked,state,readiness:answer==='counted'?'withdrawn_baseline':'reviewed'})
 vi.mocked(productionHistory.read).mockResolvedValue({...page,additions:[{...addition,state,attempts:0}]})
 const submit=dialog.getByRole('button',{name:button})
 fireEvent.click(submit)
 fireEvent.click(submit)
 if(answer==='counted'){
   expect(await screen.findByText(/Square: Withdrawn into starting count/)).toHaveFocus()
   expect(productionHistory.read).toHaveBeenCalledTimes(2)
 }else{
   expect(await screen.findByText('Review recorded. This addition can be sent now.')).toHaveFocus()
   expect(productionHistory.read).toHaveBeenCalledTimes(1)
 }
 expect(document.activeElement?.closest('article')).toBe(screen.getByRole('article'))
 expect(productionHistory.review).toHaveBeenCalledExactlyOnceWith(addition.id,'fresh',answer)
 expect(screen.queryByRole('dialog')).toBeNull()
 expect(screen.queryByText(waiting)).toBeNull()
 expect(screen.queryByRole('button',{name:'Review'})).toBeNull()
 expect(productionHistory.send).not.toHaveBeenCalled()
})

it('focuses reload when the withdrawn addition leaves the history results',async()=>{
 const dialog=await openReview()
 vi.mocked(productionHistory.review).mockResolvedValue({...blocked,state:'withdrawn_baseline',readiness:'withdrawn_baseline'})
 vi.mocked(productionHistory.read).mockResolvedValue({receipts:[],additions:[],next_offset:null})
 fireEvent.click(dialog.getByLabelText(/^Already counted/))
 fireEvent.click(dialog.getByRole('button',{name:'Withdraw'}))
 await waitFor(()=>expect(screen.queryByRole('article')).toBeNull())
 expect(screen.getByRole('button',{name:'Search or reload history'})).toHaveFocus()
})

it('keeps a refused review in the dialog',async()=>{
 const dialog=await openReview()
 vi.mocked(productionHistory.review).mockRejectedValue(new Error('This addition does not need a starting-count review.'))
 fireEvent.click(dialog.getByLabelText(/^Already counted/))
 fireEvent.click(dialog.getByRole('button',{name:'Withdraw'}))
 expect(await dialog.findByRole('alert')).toHaveTextContent('This addition does not need a starting-count review.')
 expect(dialog.getByRole('button',{name:'Withdraw'})).toBeEnabled()
 expect(screen.getByText(waiting)).toBeVisible()
})

it('recognises a starting-count change between preflight and Send',async()=>{
 vi.mocked(productionHistory.read).mockResolvedValue(preparedPage)
 vi.mocked(productionHistory.check).mockResolvedValue({...blocked,readiness:'checks_passed',message:'Ready',
   preview:[{product:'Mini',quantity:'4',location:'Shop',location_id:'L',current_count:'35'}]})
 vi.mocked(productionHistory.send).mockRejectedValue(Object.assign(new Error('Conflict'),{status:409,detail:'baseline_review: changed'}))
 vi.mocked(canDo).mockReturnValue(false)
 await open(true,true)
 fireEvent.click(screen.getByRole('button',{name:'Send'}))
 fireEvent.click(await screen.findByRole('button',{name:'Confirm send'}))
 await screen.findByText(waiting)
 expect(screen.queryByRole('alert')).toBeNull()
 expect(screen.getByText('An administrator has to review it.')).toBeVisible()
 expect(screen.queryByRole('button',{name:'Review'})).toBeNull()
})

it('asks again when the starting count changed while deciding',async()=>{
 const dialog=await openReview()
 const mapping=status.mappings[0]
 vi.mocked(square.status).mockResolvedValue({...status,revision:'new',mappings:[
   {...mapping,stock_baseline:{...mapping.stock_baseline,version:'new-count',quantity:42}},
 ]})
 fireEvent.click(dialog.getByLabelText(/^Already counted/))
 fireEvent.click(dialog.getByRole('button',{name:'Withdraw'}))
 expect(await dialog.findByRole('alert')).toHaveTextContent('The starting count changed.')
 expect(dialog.getByText(/Starting count: 42/)).toBeVisible()
 expect(dialog.getByLabelText(/^Already counted/)).not.toBeChecked()
 expect(productionHistory.review).not.toHaveBeenCalled()
})

it('shows the count for each posted product and omits pieces already included at inspection',async()=>{
 vi.mocked(canDo).mockReturnValue(true)
 const piece=receipt.outputs[0]
 vi.mocked(productionHistory.read).mockResolvedValue({...preparedPage,receipts:[{...receipt,outputs:[
   piece,{...piece,product_id:102,product_name:'Stand'},{...piece,product_id:103,product_name:'Clip',send_quantity:0},
 ]}]})
 vi.mocked(productionHistory.check).mockResolvedValue(blocked)
 vi.mocked(square.status).mockResolvedValue(status)
 await open(true,true)
 fireEvent.click(screen.getByRole('button',{name:'Check saved destination'}))
 const review=await screen.findByRole('button',{name:'Review'})
 review.focus()
 fireEvent.click(review)
 const dialog=within(screen.getByRole('dialog'))
 expect(await dialog.findByText(/Starting count: 35/)).toBeVisible()
 expect(dialog.getByText(/Stand.*4 accepted/)).toBeVisible()
 expect(dialog.getByText('No starting count yet')).toBeVisible()
 expect(dialog.queryByText(/Clip/)).toBeNull()
 fireEvent.keyDown(document,{key:'Escape'})
 expect(review).toHaveFocus()
 expect(productionHistory.review).not.toHaveBeenCalled()
})
