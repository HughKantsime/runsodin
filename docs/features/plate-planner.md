# Plate planner

**Experimental.** We have not yet confirmed in each slicer that the positions are kept when the project is opened.

ODIN leaves modifiers, negative parts, per-object settings and colours out of the exported project.

On Pro, Education and Enterprise, operators and admins can plan a batch for one printer. An administrator can change who can manage plate plans under Settings → Permissions → Models. Students use the teacher review process.

1. Set the printer’s bed width and depth. Choose 3MF projects in the library, the objects to print and the number of copies. Files that contain only G-code have no model geometry to arrange.
2. Save the plan. ODIN fits rectangular boxes around each object and can turn a copy 90 degrees. The gap between boxes and the margin at the bed edge both start at 5 mm. A plan can have up to 500 copies across 50 plates.
3. Download each arranged 3MF and open it in your slicer. ODIN exports the shapes and positions. Choose your printer, materials and print settings there. **Check the height and clearances before printing.** ODIN does not check build height or use the true outlines of the parts. Leave room for supports, brims and other additions.
4. Slice the plate yourself. ODIN does not slice or send the project to a slicer. Send the sliced file back through the slicer connection or upload it to the same organization. Keep the start of the download name, such as `odin-plan-a1b2c3d4-r1-plate-1`, to link it automatically to an empty plate. The revision number (`r1` here) must match the current plan. You can also link or unlink the sliced file by hand.
5. Check the linked file and queue it from the library as usual. Linking a file does not start a print.

Saving changes arranges the plates again and clears their sliced links. If a source file changes, rebuild the plan before downloading the project again. Large or complex models can exceed the file limits. Try fewer objects or a simpler project.
