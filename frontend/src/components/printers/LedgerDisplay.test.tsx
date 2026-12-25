import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import PrinterCard from './PrinterCard'
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: "admin", group_id: null }) }))
vi.mock('../../api', () => ({ printers: { assignSlotSpool: vi.fn(), toggleLights: vi.fn(), setSpeed: vi.fn() } }))
afterEach(cleanup)
const localSlot={id:1,slot_number:1,color_hex:'123456',material_type:'PLA',color:'Test blue',remaining:45,assigned_spool_id:null,spool_confirmed:false}
const base:any={id:42,name:'Test U1',nickname:null,model:'Test printer',is_active:true,api_type:'moonraker',api_host:null,has_api_key:false,camera_url:null,bed_temp:null,bed_target_temp:null,nozzle_temp:null,nozzle_target_temp:null,gcode_state:null,print_stage:null,lights_on:null,tags:[],machine_type:'U1',filament_slots:[localSlot]}
function setup(overrides:any={}) {
 const onUpdateSlot=vi.fn(),onScanSpool=vi.fn(),onSyncAms=vi.fn()
 const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
 const rendered=render(<QueryClientProvider client={client}><PrinterCard printer={{...base,...overrides}} allFilaments={[]} spools={[]} onDelete={vi.fn()} onToggleActive={vi.fn()} onUpdateSlot={onUpdateSlot} onEdit={vi.fn()} onSyncAms={onSyncAms} onScanSpool={onScanSpool}/></QueryClientProvider>)
 return {...rendered,onUpdateSlot,onScanSpool,onSyncAms}
}
it('external mapped slots show Ledger material/color/remaining and never allow local edits',()=>{
 const {onUpdateSlot,onScanSpool,onSyncAms}=setup({api_type:'bambu',api_host:'printer.invalid',has_api_key:true,filament_source:'filament-ledger',filament_source_status:'fresh',filament_slots:[{...localSlot,display_name:'Tool 1',mapping_status:'mapped',material_type:'PLA+',external_spool_id:765}]})
 expect(screen.getByText('Filament Ledger · read only')).toBeInTheDocument()
 const slot=screen.getByLabelText('Tool 1');expect(within(slot).getByText('PLA+')).toBeInTheDocument();expect(within(slot).getByText('Test blue')).toBeInTheDocument();expect(within(slot).getByText('Mapped spool #765')).toBeInTheDocument();expect(within(slot).getByText('45% remaining')).toBeInTheDocument();expect(slot.querySelector('svg circle:nth-child(2)')).toHaveAttribute('stroke','#123456')
 fireEvent.click(slot)
 expect(screen.queryByRole('dialog')).not.toBeInTheDocument();expect(screen.queryByLabelText('Scan spool QR code')).not.toBeInTheDocument();expect(screen.queryByTitle('Slots need spool assignment')).not.toBeInTheDocument();expect(screen.queryByText('(click to edit)')).not.toBeInTheDocument();expect(screen.queryByTitle('Sync filament state from printer')).not.toBeInTheDocument()
 expect(onUpdateSlot).not.toHaveBeenCalled();expect(onScanSpool).not.toHaveBeenCalled();expect(onSyncAms).not.toHaveBeenCalled()
})
it('partial mappings distinguish unknown mapping from an empty spool',()=>{
 setup({filament_source:'filament-ledger',filament_source_status:'partial',filament_slots:[{...localSlot,display_name:'Tool 2',mapping_status:'unmapped',color_hex:null,material_type:null}]})
 expect(screen.getByRole('status')).toHaveTextContent('Some slots could not be matched or read from Filament Ledger.')
 expect(within(screen.getByLabelText('Tool 2')).getByText('Unmapped')).toBeInTheDocument();expect(screen.queryByText('Empty')).not.toBeInTheDocument()
})
it('keeps Ledger material within two lines and preset within one with full titles', () => {
 const material = 'Support for PLA and PETG with a very long material name'
 const preset = 'BambuPETGVeryLongUnbrokenPresetNameForNarrowCards'
 setup({ filament_source: 'filament-ledger', filament_source_status: 'fresh', filament_slots: [{ ...localSlot, display_name: 'Tool 1', mapping_status: 'mapped', material_type: material, preset }] })
 expect(screen.getByTitle(material)).toHaveClass('line-clamp-2', '[overflow-wrap:anywhere]')
 expect(screen.getByTitle(`preset: ${preset}`)).toHaveClass('truncate', 'overflow-hidden', 'min-w-0')
 expect(screen.getByTitle(`preset: ${preset}`)).not.toHaveClass('line-clamp-2')
})
it('Ledger outage reports unavailable and offers no local assignment tools',()=>{
 setup({filament_source:'filament-ledger',filament_source_status:'unavailable',filament_slots:[{...localSlot,display_name:'Tool 3',mapping_status:'unavailable',color_hex:null,material_type:null,remaining:null}]})
 expect(screen.getByRole('status')).toHaveTextContent('Filament Ledger is unavailable.')
 expect(within(screen.getByLabelText('Tool 3')).getByText('Spool information unavailable')).toBeInTheDocument();expect(screen.queryByText('Empty')).not.toBeInTheDocument();expect(screen.queryByLabelText('Scan spool QR code')).not.toBeInTheDocument()
})
it('unknown remaining amount does not render a full spool estimate',()=>{
 setup({filament_source:'filament-ledger',filament_source_status:'fresh',filament_slots:[{...localSlot,display_name:'Tool 1',mapping_status:'mapped',remaining:null}]})
 const slot=screen.getByLabelText('Tool 1');expect(within(slot).getByText('Remaining amount unknown')).toBeInTheDocument();expect(slot.querySelector('svg')).toBeNull();expect(within(slot).getByLabelText('Spool color')).toHaveStyle({backgroundColor:'#123456'})
})
it('ordinary local printer retains editable slot and QR scanning',()=>{
 setup()
 expect(screen.getByText('Loaded Filaments')).toBeInTheDocument();expect(screen.getByLabelText('Scan spool QR code')).toBeInTheDocument();expect(screen.getByTitle('Slots need spool assignment')).toBeInTheDocument()
 const color=screen.getByText('Test blue');fireEvent.click(color.parentElement!)
 expect(screen.getByRole('dialog',{name:'Select filament for slot 1'})).toBeInTheDocument()
})

it.each(['classic', 'foundry', 'fjord'])('shows a read-only external rack position in %s', family => {
  document.documentElement.dataset.themeFamily = family
  try {
    setup({ model: 'H3C', machine_type: 'H3C', api_type: 'bambu', filament_source: 'filament-ledger',
      filament_source_status: 'partial', filament_slots: [{ ...localSlot, externally_fed: true,
        filament_type: 'TPU', material_type: 'TPU', mapping_status: 'unmapped', color_hex: 'AABBCC' }] })
    const slot = within(screen.getByRole('listitem'))
    expect(slot.getByText('External feed')).toBeVisible()
    expect(slot.getByText('TPU')).toBeVisible()
    expect(slot.getByLabelText('Spool color')).toHaveStyle({ backgroundColor: '#AABBCC' })
    expect(slot.queryByRole('button')).toBeNull()
  } finally {
    document.documentElement.dataset.themeFamily = 'classic'
  }
})

it('counts an unassigned material without a colour, excluding empty and external slots', () => {
  const plain = { ...localSlot, color_hex: null, color: null, material_type: null, filament_type: 'PETG' }
  setup({ filament_slots: [plain, { ...plain, id: 2, slot_number: 2, filament_type: 'empty' },
    { ...plain, id: 3, slot_number: 3, externally_fed: true }] })
  expect(screen.getByTitle('Slots need spool assignment')).toHaveTextContent(/^1$/)
})
