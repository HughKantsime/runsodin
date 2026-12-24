# Printer guides

- [Elegoo Centauri Carbon 2 (Experimental)](elegoo-cc2.md)
- [Elegoo SDCP](elegoo.md)
- [Ultimaker (Experimental)](ultimaker.md)
- [OctoPrint (Experimental)](octoprint.md)
- [Creality K1](creality-k1.md)
- [Moonraker discovery](moonraker-discovery.md)
- [Confirming a clear build plate](plate-cleared.md)

## Anycubic Kobra S1 with Moonraker

The printer card marks the slot the ACE reports is feeding filament.

For spools without a tag, the ACE reports the colour last set for that slot on the printer’s screen. Catalogue names and sealed-roll suggestions use a material or colour you save by hand in ODIN, even if you save plain PLA when the ACE reports PLA-Silk. If you mark the slot empty, ODIN shows no matches. A manual sync through the API (`POST /api/printers/{id}/sync-ams`) restores the printer’s values.

## Other Moonraker multi-colour units

Once ODIN has read a slot, it keeps a material or colour you save by hand until the printer reports a different material or colour for that slot or says the slot is empty. The same applies if you mark the slot empty. If you haven’t edited the slot, ODIN also picks up changes to the colour name.

## Anycubic LAN

Once ODIN has read a slot, it keeps a material or colour you save by hand until the printer reports a different material or colour for that slot or says the slot is empty. The same applies if you mark the slot empty. If the printer reports a new material without a colour, ODIN clears any colour you entered by hand.

## Klipper with Moonraker

The printer card marks the feeding slot when the `mmu` object reports the current gate and confirms that filament is loaded.

## AMS drying (Experimental)

You can start and stop drying in a Bambu AMS 2 Pro or AMS HT from printer details. Starting is off by default. We have not tried this on a real printer yet.

A platform administrator can turn on **Allow starting AMS drying (Experimental)** in **Settings → General** for the whole installation. This lets anyone who can edit the printer turn on the AMS heater while the printer is idle.

Check the filament in every slot first. Choose **Dry filament** and review the temperature and hours before choosing **Dry**. The filament with the lowest temperature limit sets the limit for the entire unit. ODIN uses 45 °C for unrecognized materials. If the button is unavailable, the explanation appears beside it.

**Stop drying** sends a request immediately, even during a print or with starting turned off. Check the AMS if the printer does not answer. It may still be heating. The printer card shows the last reported status, so a change can take time to appear. For rack printers, use the printer itself.
