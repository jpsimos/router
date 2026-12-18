#!/usr/bin/env python3

'''
	Author Jacob A. Psimos
	
	Creates and manages a 'router.py' instance.
'''

import os
import sys
import argparse
import syslog
import signal
import shutil
import traceback
import helpers
from router import Router

# Globals
receivedSigQuit = False

def SignalHandler(signum, frame):
	global receivedSigQuit
	if signum == signal.SIGQUIT:
		receivedSigQuit = True
		
	syslog.syslog(syslog.LOG_INFO, f'Signal handler called with signal {signum}')

def ParseArguments():
	defaultConfig = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'config.json')
	parser = argparse.ArgumentParser(
		description = 'linux router service (Author Jacob A. Psimos)'
	)
	parser.add_argument(
		'-c', '--config',
		default = defaultConfig,
		help = 'Use provided config file.'
	)
	cmdGroup = parser.add_mutually_exclusive_group(required = True)
	cmdGroup.add_argument('-s', '--start', action = 'store_true', help = 'Start the router service.')
	cmdGroup.add_argument('-S', '--stop', action = 'store_true', help = 'Stop the router service.')
	cmdGroup.add_argument('-r', '--restart', action = 'store_true', help = 'Restart the router service.')
	cmdGroup.add_argument('-R', '--reload', action = 'store_true', help = 'Reload the router service.')
	
	args = parser.parse_args()
	
	if args.start:
		command = helpers.COMMAND_START
	elif args.stop:
		command = helpers.COMMAND_STOP
	elif args.restart:
		command = helpers.COMMAND_RESTART
	elif args.reload:
		command = helpers.COMMAND_RELOAD
	else:
		command = helpers.COMMAND_NONE
		
	return args.config, command

def Main():
	exitValue = helpers.EXIT_SUCCESS
	configFilePath = None
	command = helpers.COMMAND_NONE
	routerInstance = None
	
	syslog.openlog(
		ident = 'router ' + os.path.basename(sys.argv[0]) + ': ',
		logoption = syslog.LOG_PID | syslog.LOG_PERROR,
		facility = syslog.LOG_LOCAL0
	)
	signal.signal(signal.SIGQUIT, SignalHandler)
	
	try:
		configFilePath, command = ParseArguments()
		routerInstance = Router(configFilePath)
		
		if not os.path.isdir('/run/router'):
			os.mkdir('/run/router', mode = 0o0770)
		shutil.chown('/run/router', group = 'router')
		os.chmod('/run/router', 0o0770)
		
	except Exception as initializationException:
		exitValue = helpers.EXIT_FAIL
		command = helpers.COMMAND_NONE
		syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} Initialization error: {initializationException}\n{traceback.format_exc()}')
	
	try:
		ok = True
		if command == helpers.COMMAND_START:
			ok = routerInstance.Start()
		elif command == helpers.COMMAND_STOP:
			ok = routerInstance.Stop()
		elif command == helpers.COMMAND_RESTART:
			ok = routerInstance.Restart()
		elif command == helpers.COMMAND_RELOAD:
			ok = routerInstance.Reload()
			
		if not ok:
			exitValue = helpers.EXIT_FAIL
			
	except Exception as runtimeException:
		exitValue = helpers.EXIT_FAIL
		syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} Command error: {runtimeException}\n{traceback.format_exc()}')

	syslog.closelog()
	return exitValue

if __name__ == '__main__':
	sys.exit(Main())
