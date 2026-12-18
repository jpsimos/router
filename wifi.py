#!/usr/bin/env python3

'''
	Author Jacob A. Psimos
	
	Utility to interact with configured hostapd instances.
'''

import os
import sys
import json
import argparse
import subprocess
import threading
import signal
import time
import helpers

# Globals
receivedSigQuit = False

def SignalHandler(signum, frame):
	global receivedSigQuit
	if signum in (signal.SIGQUIT, signal.SIGINT):
		receivedSigQuit = True

def ParseArguments():
	defaultConfig = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'config.json')
	parser = argparse.ArgumentParser(
		description = 'linux router wifi (Author Jacob A. Psimos)'
	)
	parser.add_argument('-c', '--config', default = defaultConfig, help = 'Use provided config file.')
	parser.add_argument('-i', '--interface', default = None, help = 'Use specific interface name.')
	parser.add_argument('command', choices = ('stas', 'signals', 'monitor'), help = 'Command to execute.')
	
	args = parser.parse_args()
	interface = helpers.SanitizeInterfaceName(args.interface) if args.interface is not None else None
	return args.config, interface, args.command
	
def GetStas(config : dict, interface : str = None) -> tuple[bool, list]:
	hadError = False
	stas = []
	
	for hostapdInstanceName, cfg in config.get('hostapd', {}).items():
		if cfg.get('enable', True) is False:
			continue
			
		hostapdInterface = helpers.SanitizeInterfaceName(cfg['interface'])
		if interface is not None and interface != hostapdInterface:
			continue
		
		proc = subprocess.run(
			['hostapd_cli', '-p', '/run/router', '-i', hostapdInterface, 'list_sta'],
			capture_output = True,
			text = True
		)
		
		if proc.returncode == 0:
			staList = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
			
			for sta in staList:
				staProc = subprocess.run(
					['hostapd_cli', '-p', '/run/router', '-i', hostapdInterface, 'sta', sta],
					capture_output = True,
					text = True
				)
				
				if staProc.returncode == 0:
					staObject = {
						'sta' : sta,
						'interface' : hostapdInterface,
						'timestamp' : time.monotonic()
					}
					
					for info in staProc.stdout.splitlines():
						infoFields = info.split('=', 1)
						if len(infoFields) == 2:
							staObject[infoFields[0]] = infoFields[1]
								
					stas.append(staObject)
				else:
					hadError = True
		else:
			hadError = True
		
	return not hadError, stas
	
def GetSignals(config : dict, interface : str = None) -> tuple[bool, list]:
	success, stas = GetStas(config, interface)
	hadError = not success
	signals = []
	
	for sta in stas:
		if helpers.IsValidHwAddress(sta['sta']):
			proc = subprocess.run(
				[
					'hostapd_cli',
					'-p', '/run/router',
					'-i', helpers.SanitizeInterfaceName(sta['interface']),
					'poll_sta',
					sta['sta']
				],
				capture_output = True,
				text = True
			)
			if proc.returncode == 0:
				time.sleep(helpers.RandomInRange(0.1, 0.25))

	if not hadError:
		success, stas = GetStas(config, interface)
		hadError = not success
	
	if not hadError:
		for sta in stas:
			if all(k in sta for k in ('sta', 'signal', 'interface')):
				signals.append({
					'sta' : sta['sta'],
					'signal' : sta['signal'],
					'interface' : helpers.SanitizeInterfaceName(sta['interface']),
					'timestamp' : time.monotonic()
				})
			
	return not hadError, signals
	
def MonitorThread(config : dict, interface : str = None):
	global receivedSigQuit
	
	while not receivedSigQuit:
		success, signals = GetSignals(config, interface)
		if success:
			print(json.dumps(signals), flush = True)
			time.sleep(helpers.RandomInRange(0.1, 0.24))
		else:
			break

def WiFiMain() -> int:
	configFile, interface, command = ParseArguments()
	config = helpers.LoadConfig(configFile, log = False)
	if config is None:
		return helpers.EXIT_FAIL
		
	signal.signal(signal.SIGQUIT, SignalHandler)
	signal.signal(signal.SIGINT, SignalHandler)
	
	if command == 'stas':
		ok, stas = GetStas(config, interface)
		print(json.dumps(stas))
		return helpers.EXIT_SUCCESS if ok else helpers.EXIT_FAIL
		
	elif command == 'signals':
		ok, signals = GetSignals(config, interface)
		print(json.dumps(signals))
		return helpers.EXIT_SUCCESS if ok else helpers.EXIT_FAIL
		
	elif command == 'monitor':
		monitorThread = threading.Thread(target = MonitorThread, args = (config, interface))
		monitorThread.start()
		monitorThread.join()
		return helpers.EXIT_SUCCESS
		
	return helpers.EXIT_FAIL
		
if __name__ == '__main__':
	sys.exit(WiFiMain())
