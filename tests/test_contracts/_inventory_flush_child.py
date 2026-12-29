"""Use the test broker's port and run the normal MQTT daemon entry point."""
import os
import runpy

from modules.printers.adapters.bambu import BambuPrinter


if __name__ == '__main__':
    BambuPrinter.MQTT_PORT = int(os.environ['SAMPLE_MQTT_PORT'])
    runpy.run_module('modules.printers.monitors.mqtt_monitor', run_name='__main__')
