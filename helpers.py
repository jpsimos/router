#!/usr/bin/env python3

'''
	Author Jacob A. Psimos
	
	Helper procedures.
	
	Note: invalid return codes from subprocesses does not trigger an exception.
	Unless something goes horribly wrong, these procedures return true or false rather than raising an exception.
'''

import sys
import shlex
import os
import syslog
import json
import traceback
import time
import signal
import subprocess
import re
import random
import ipaddress
from collections import defaultdict

# Definitions
EXIT_SUCCESS = 0
EXIT_FAIL = 1
COMMAND_NONE = 0
COMMAND_STOP = -1
COMMAND_START = -2
COMMAND_RESTART = -3
COMMAND_RELOAD = -4
LINK_UP = 'up'
LINK_DOWN = 'down'

WIFI_CHANNELS = {
	'2.4' : [
		{ 'channel' : 1, 'frequency' : 2412 },
		{ 'channel' : 2, 'frequency' : 2417 },
		{ 'channel' : 3, 'frequency' : 2422 },
		{ 'channel' : 4, 'frequency' : 2427 },
		{ 'channel' : 5, 'frequency' : 2432 },
		{ 'channel' : 6, 'frequency' : 2437 },
		{ 'channel' : 7, 'frequency' : 2442 },
		{ 'channel' : 8, 'frequency' : 2447 },
		{ 'channel' : 9, 'frequency' : 2452 },
		{ 'channel' : 10, 'frequency' : 2457 },
		{ 'channel' : 11, 'frequency' : 2462 },
		{ 'channel' : 12, 'frequency' : 2467 },
		{ 'channel' : 13, 'frequency' : 2472 },
		{ 'channel' : 14, 'frequency' : 2484 }
	],
	'5' : [
		{ 'channel' : 36, 'frequency' : 5180 },
		{ 'channel' : 40, 'frequency' : 5200 },
		{ 'channel' : 44, 'frequency' : 5220 },
		{ 'channel' : 48, 'frequency' : 5240 },
		{ 'channel' : 52, 'frequency' : 5260 },
		{ 'channel' : 56, 'frequency' : 5280 },
		{ 'channel' : 60, 'frequency' : 5300 },
		{ 'channel' : 64, 'frequency' : 5320 },
		{ 'channel' : 68, 'frequency' : 5340 },
		{ 'channel' : 72, 'frequency' : 5360 },
		{ 'channel' : 76, 'frequency' : 5380 },
		{ 'channel' : 80, 'frequency' : 5400 },
		{ 'channel' : 84, 'frequency' : 5420 },
		{ 'channel' : 88, 'frequency' : 5440 },
		{ 'channel' : 92, 'frequency' : 5460 },
		{ 'channel' : 96, 'frequency' : 5480 },
		{ 'channel' : 100, 'frequency' : 5500 },
		{ 'channel' : 104, 'frequency' : 5520 },
		{ 'channel' : 108, 'frequency' : 5540 },
		{ 'channel' : 112, 'frequency' : 5560 },
		{ 'channel' : 116, 'frequency' : 5580 },
		{ 'channel' : 120, 'frequency' : 5600 },
		{ 'channel' : 124, 'frequency' : 5620 },
		{ 'channel' : 128, 'frequency' : 5640 },
		{ 'channel' : 132, 'frequency' : 5660 },
		{ 'channel' : 136, 'frequency' : 5680 },
		{ 'channel' : 140, 'frequency' : 5700 },
		{ 'channel' : 144, 'frequency' : 5720 },
		{ 'channel' : 149, 'frequency' : 5745 },
		{ 'channel' : 153, 'frequency' : 5765 },
		{ 'channel' : 157, 'frequency' : 5785 },
		{ 'channel' : 161, 'frequency' : 5805 },
		{ 'channel' : 165, 'frequency' : 5825 },
		{ 'channel' : 169, 'frequency' : 5845 },
		{ 'channel' : 173, 'frequency' : 5865 },
		{ 'channel' : 177, 'frequency' : 5885 }
	]
}

'''
	Gets a random number within an inclusive range.
	Returns: <randomValue>
'''
def RandomInRange(inclusiveMin, inclusiveMax):
	if inclusiveMin > inclusiveMax:
		raise ValueError("inclusive_min must be <= inclusive_max")
		
	return random.uniform(inclusiveMin, inclusiveMax)

'''
	Determines if all characters in a string are valid hex (e.g. 0-9, A-F, 0x.)
	Returns: <isHex: bool>
'''
def IsHex(hexStr : str) -> bool:
	if not isinstance(hexStr, str):
		return False
	return bool(re.fullmatch(r'(?:0[xX])?[0-9a-fA-F]+', hexStr.strip()))

'''
	Loads the specified config json file.
	Returns: <config: dict>
'''
def LoadConfig(configFilePath : str, log : bool = True) -> dict:
	hadError = False
	haveWanInterface = False
	config = None
	sanitizedFileName = SanitizeFileName(configFilePath, allowSlashes = True)
	
	with open(sanitizedFileName, 'r', encoding = 'utf-8') as configFile:
		config = json.loads(configFile.read())

	# Verify the provided interfaces in the config. Should be only one WAN interface.
	# Skip type == 'bridge' because bridges are created dynamically by SetupBridges().
	if 'interfaces' in config.keys():
		for configInterfaceName, ifCfg in config['interfaces'].items():
			ifType = ifCfg.get('type', '').lower()
			if ifType == 'bridge':
				continue
				
			if InterfaceExists(configInterfaceName, ifCfg.get('hwaddr')):
				if ifType == 'wan':
					if not haveWanInterface:
						haveWanInterface = True
					else:
						hadError = True
						raise Exception(f'{__file__}:{sys._getframe().f_lineno} Interface {configInterfaceName} conflicts for type "wan."')
			elif log:
				syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} Interface {configInterfaceName} does not exist or does not match the expected hwaddr.')
	
	if hadError is True:
		config = None
		
	return config
	
'''
	Reads a pid from the pidfile provided.
	Returns: <pid : int> or None if error.
'''
def GetPidFile(pidFile : str, deletePidfile : bool = True):
	pid = None

	if os.path.isfile(pidFile):
		try:
			with open(pidFile, 'r', encoding = 'utf-8') as pidFileDescriptor:
				pidString = pidFileDescriptor.read().strip()
				
			if len(pidString) > 0 and pidString.isdigit():
				pid = int(pidString)
		except OSError:
			pid = None
			
		if deletePidfile:
			try:
				os.unlink(pidFile)
			except OSError:
				pass
				
	return pid

'''
	Verifies that /proc/<pid>/comm matches expectedComm to avoid killing a recycled PID.
	Returns: <matches : bool>
'''
def PidMatchesComm(pid : int, expectedComm : str) -> bool:
	if pid is None or pid <= 0:
		return False
	try:
		with open(f'/proc/{pid}/comm', 'r', encoding = 'utf-8') as commFile:
			return commFile.read().strip() == expectedComm
	except OSError:
		return False

'''
	Safely stops a daemon PID after verifying /proc/<pid>/comm, waits for exit,
	escalates to SIGKILL if needed, and unlinks pidFile after the process exits.
	Returns: <success : bool>
'''
def StopPidAndWait(pid : int, expectedComm : str, pidFile : str = None, timeout : float = 3.0) -> bool:
	hadError = False
	
	if PidMatchesComm(pid, expectedComm):
		try:
			os.kill(pid, signal.SIGTERM)
		except ProcessLookupError:
			pass
		except OSError:
			hadError = True
			
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			if not os.path.exists(f'/proc/{pid}'):
				break
			time.sleep(0.05)
			
		if os.path.exists(f'/proc/{pid}') and PidMatchesComm(pid, expectedComm):
			try:
				os.kill(pid, signal.SIGKILL)
			except ProcessLookupError:
				pass
			except OSError:
				hadError = True
				
			killDeadline = time.monotonic() + 1.0
			while time.monotonic() < killDeadline:
				if not os.path.exists(f'/proc/{pid}'):
					break
				time.sleep(0.05)
				
			if os.path.exists(f'/proc/{pid}'):
				hadError = True
	elif os.path.exists(f'/proc/{pid}'):
		# PID exists but belongs to a different process; do not kill it.
		syslog.syslog(syslog.LOG_WARNING, f'{__file__}:{sys._getframe().f_lineno} Refusing to signal PID {pid}: comm does not match {expectedComm}.')
		
	if pidFile and os.path.isfile(pidFile):
		try:
			os.unlink(pidFile)
		except OSError:
			hadError = True
			
	return not hadError

'''
	Gets the hostname from /etc/hostname.
	Returns: <hostName: str>
'''
def GetHostName():
	hostName = None
	with open('/etc/hostname', 'r', encoding = 'utf-8') as hostNameFile:
		hostName = hostNameFile.read().strip()
	return hostName
	
'''
	Removes any semicolons, backticks, dollar signs and back slashes.
	Returns: <shellString: str>
'''
def SanitizeShellString(shellString: str) -> str:
	return shellString.replace(';', '').replace('`', '').replace('\\', '').replace('$', '')
	
'''
	Removes anything other than digits, alpha, spaces, periods, dashes and underscores from a filename.
	Optionally allow slashes. Loops out repeated ".." sequences and normalizes path components.
	Note: callers accepting untrusted paths should also enforce an allowed base dir with os.path.realpath().
	Returns: <sanitizedFilename : str>
'''
def SanitizeFileName(fileName : str, allowSlashes : bool = False) -> str:
	if not isinstance(fileName, str):
		return ''
	sanitizedFilename = ''.join(
		c for c in fileName
		if c.isalnum() or c in (' ', '.', '-', '_') or (allowSlashes is True and c == '/')
	)
	while '..' in sanitizedFilename:
		sanitizedFilename = sanitizedFilename.replace('..', '')
	if allowSlashes and sanitizedFilename:
		sanitizedFilename = os.path.normpath(sanitizedFilename)
		if sanitizedFilename == '..' or sanitizedFilename.startswith('../') or '/..' in sanitizedFilename:
			return ''
	return sanitizedFilename
	
'''
	Removes anything other than digits, alpha, periods, dashes and underscores from a network interface name.
	Returns: <sanitizedInterfaceName : str>
'''
def SanitizeInterfaceName(interfaceName : str) -> str:
	if not isinstance(interfaceName, str):
		return ''
	sanitizedInterfaceName = ''.join(c for c in interfaceName if c.isalnum() or c in ('.', '-', '_'))
	while '..' in sanitizedInterfaceName:
		sanitizedInterfaceName = sanitizedInterfaceName.replace('..', '')
	return sanitizedInterfaceName
	
'''
	Removes any invalid characters from an iptables chain name.
	Returns: <sanitizedChainName: str>
'''
def SanitizeIptablesChainName(chainName: str) -> str:
	if not isinstance(chainName, str):
		return ''
	return re.sub(r'[^a-zA-Z0-9_-]+', '', chainName)
	
'''
	Determines if an IPv4 address is valid (e.g. 1.2.3.4, octets 0-255).
	If allowRange is True, addresses like 1.2.3.4/24 are valid.
	Returns: <isValid: bool>
'''
def IsValidIpAddress(ipAddress : str, allowRange : bool = False) -> bool:
	ipAddress = ipAddress.strip()
	
	try:
		ipaddress.IPv4Address(ipAddress)
		return True
	except ValueError:
		pass
		
	if allowRange:
		try:
			ipaddress.ip_network(ipAddress, strict = False)
			return True
		except ValueError:
			pass
		
	return False
	
'''
	Sanitizes an IPv4 address.
	Returns: <ipAddress: str> or None if error
'''
def SanitizeIpAddress(ipAddress : str) -> str:
	ipAddress = ipAddress.strip()
	
	try:
		return str(ipaddress.IPv4Address(ipAddress))
	except ValueError:
		pass
		
	return None
	
'''
	Determines if a HW address is valid (e.g. 11:22:33:44:55:66.)
	Returns: <isValid: bool>
'''
def IsValidHwAddress(hwAddress : str) -> bool:
	if not isinstance(hwAddress, str):
		return False
	parts = hwAddress.strip().replace('-', ':').split(':')
	if len(parts) != 6:
		return False
	return all(len(p) == 2 and IsHex(p) for p in parts)
	
'''
	Sanitizes a hardware address.
	Returns: <hwAddress: str> or None if error
'''
def SanitizeHwAddress(hwAddress : str) -> str:
	if not IsValidHwAddress(hwAddress):
		return None
	parts = hwAddress.strip().replace('-', ':').split(':')
	return ':'.join(p.lower() for p in parts)
	
'''
	Determines if a network interface exists.
	Optionally enforces a strict hardware address check.
	Returns: <exists: bool>
'''
def InterfaceExists(interfaceName : str, expectedHwAddr : str = None) -> bool:
	sanitized = SanitizeInterfaceName(interfaceName)
	if not sanitized:
		return False
	sysfsPath = os.path.join('/sys/class/net', sanitized)
	sysfsAddressFilePath = os.path.join(sysfsPath, 'address')
	doesHwAddrMatch = True if expectedHwAddr is None else False
	exists = os.path.islink(sysfsPath)
	
	if exists and expectedHwAddr is not None:
		try:
			with open(sysfsAddressFilePath, 'r', encoding = 'utf-8') as sysfsAddressFile:
				sysfsAddress = sysfsAddressFile.read().strip()
				if IsValidHwAddress(sysfsAddress) and IsValidHwAddress(expectedHwAddr):
					doesHwAddrMatch = (expectedHwAddr.lower() == sysfsAddress.lower())
		except OSError:
			doesHwAddrMatch = False

	return exists and doesHwAddrMatch
	
'''
	Gets the hardware address for a network interface.
	Returns: <returnHwAddress: str> or None if error.
'''
def GetInterfaceHwAddress(interfaceName : str) -> str:
	sanitized = SanitizeInterfaceName(interfaceName)
	if not sanitized:
		return None
	sysfsPath = os.path.join('/sys/class/net', sanitized)
	sysfsAddressFilePath = os.path.join(sysfsPath, 'address')
	returnHwAddress = None
	
	if os.path.islink(sysfsPath):
		try:
			with open(sysfsAddressFilePath, 'r', encoding = 'utf-8') as sysfsAddressFile:
				sysfsAddress = sysfsAddressFile.read().strip()
				if IsValidHwAddress(sysfsAddress):
					returnHwAddress = sysfsAddress.lower()
		except OSError:
			returnHwAddress = None
				
	return returnHwAddress
	
'''
	Removes all altnames from a network interface.
	Returns: <success: bool>
'''
def RemoveInterfaceAltnames(interfaceName : str) -> bool:
	hadError = False
	sanitizedInterfaceName = SanitizeInterfaceName(interfaceName)

	proc = subprocess.run(
		['ip', 'link', 'show', sanitizedInterfaceName],
		capture_output = True,
		text = True
	)
	
	if proc.returncode == 0:
		altnames = re.findall(r"(?m)^\s*altname\s+(\S+)", proc.stdout)
		
		for altname in altnames:
			sanitizedAltname = SanitizeInterfaceName(altname)
			proc = subprocess.run(
				['ip', 'link', 'property', 'del', sanitizedInterfaceName, 'altname', sanitizedAltname],
				capture_output = True,
				text = True
			)
			if proc.returncode != 0:
				hadError = True
	else:
		hadError = True
			
	return not hadError
	
'''
	Runs rfkill block or unblock on wifi only (does not touch Bluetooth or other radios).
	Returns: <success: bool>
'''
def RunRfkill(unblockAll : bool = True) -> bool:
	hadError = False
	
	proc = subprocess.run(
		[
			'rfkill',
			'unblock' if unblockAll is True else 'block',
			'wifi'
		],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Removes all IP addresse(s) from a network interface.
	Returns: <success: bool>
'''
def FlushIpAddresses(interfaceName : str) -> bool:
	hadError = False
	sanitizedInterfaceName = SanitizeInterfaceName(interfaceName)

	proc = subprocess.run(
		['ip', 'address', 'flush', 'dev', sanitizedInterfaceName],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Enables or disables promiscuous mode on a network interface.
	Returns: <success: bool>
'''
def SetInterfacePromisc(interfaceName : str, enablePromisc : bool = True) -> bool:
	hadError = False
	sanitizedInterfaceName = SanitizeInterfaceName(interfaceName)

	proc = subprocess.run(
		['ip', 'link', 'set', sanitizedInterfaceName, 'promisc', 'on' if enablePromisc else 'off'],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Enables or disables ipv4 forwarding in the kernel.
	Returns: <success: bool>
'''
def SetIPv4Forwarding(enableForwarding : bool = True) -> bool:
	hadError = False
	sysctlValue = 1 if enableForwarding else 0

	proc = subprocess.run(
		['sysctl', '-q', '-w', f'net.ipv4.ip_forward={sysctlValue}'],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Adds an ip address, subnet, broadcast address, and metric to a network interface.
	Returns: <success: bool>
'''
def AddIpAddress(interfaceName : str, ipAddress : str, ipSubnet : int, broadcastAddress : str, metric : int) -> bool:
	hadError = False
	sanitizedIpAddress = SanitizeIpAddress(ipAddress)
	sanitizedBroadcastAddress = SanitizeIpAddress(broadcastAddress)
	sanitizedInterfaceName = SanitizeInterfaceName(interfaceName)
	
	try:
		subnetInt = int(ipSubnet)
	except (TypeError, ValueError):
		return False
		
	if not (0 <= subnetInt <= 32):
		return False
		
	if (
		InterfaceExists(sanitizedInterfaceName)
		and sanitizedIpAddress is not None
		and sanitizedBroadcastAddress is not None
	):
		proc = subprocess.run(
			[
				'ip',
				'address',
				'add',
				f'{sanitizedIpAddress}/{subnetInt}',
				'broadcast',
				sanitizedBroadcastAddress,
				'metric',
				str(int(metric)),
				'dev',
				sanitizedInterfaceName
			],
			capture_output = True,
			text = True
		)
		
		if proc.returncode != 0:
			hadError = True
	else:
		hadError = True
			
	return not hadError

'''
	Sets STP on or off for the specified bridge interface.
	Returns: <success: bool>
'''
def SetBridgeSTP(bridgeInterfaceName : str, enableStp : bool) -> bool:
	hadError = False
	sanitizedBridgeInterfaceName = SanitizeInterfaceName(bridgeInterfaceName)
	
	proc = subprocess.run(
		[
			'ip',
			'link',
			'set',
			sanitizedBridgeInterfaceName,
			'type',
			'bridge',
			'stp_state',
			'1' if enableStp else '0'
		],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Bridges a network interface.
	Returns: <success: bool>
'''
def BridgeInterface(interfaceName : str, bridgeInterfaceName : str) -> bool:
	hadError = False
	sanitizedInterfaceName = SanitizeInterfaceName(interfaceName)
	sanitizedBridgeInterfaceName = SanitizeInterfaceName(bridgeInterfaceName)
	
	proc = subprocess.run(
		['ip', 'link', 'set', sanitizedInterfaceName, 'master', sanitizedBridgeInterfaceName],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Unbridges a network interface.
	Returns: <success: bool>
'''
def UnbridgeInterface(interfaceName : str) -> bool:
	hadError = False
	sanitizedInterfaceName = SanitizeInterfaceName(interfaceName)
	
	proc = subprocess.run(
		['ip', 'link', 'set', sanitizedInterfaceName, 'nomaster'],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Sets a network interface up or down
'''
def SetInterface(interfaceName : str, linkUpDown : str) -> bool:
	hadError = False
	sanitizedInterfaceName = SanitizeInterfaceName(interfaceName)
	sanitizedUpDown = linkUpDown.strip().lower()
	
	if sanitizedUpDown not in (LINK_UP, LINK_DOWN):
		return False
	
	proc = subprocess.run(
		['ip', 'link', 'set', sanitizedInterfaceName, sanitizedUpDown],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Sets a network interface down.
	Returns: <success: bool>
'''
def InterfaceDown(interfaceName : str) -> bool:
	return SetInterface(interfaceName, LINK_DOWN)
	
'''
	Sets a network interface up.
	Returns: <success: bool>
'''
def InterfaceUp(interfaceName : str) -> bool:
	return SetInterface(interfaceName, LINK_UP)
	
'''
	Creates a bridge interface.
	Returns: <success: bool>
'''
def CreateBridgeInterface(bridgeInterfaceName : str, bridgeHwAddress : str) -> bool:
	hadError = False
	sanitizedInterfaceName = SanitizeInterfaceName(bridgeInterfaceName)
	sanitizedHwAddress = SanitizeHwAddress(bridgeHwAddress)
	
	if not sanitizedInterfaceName or sanitizedHwAddress is None:
		return False
	
	proc = subprocess.run(
		[
			'ip',
			'link',
			'add',
			'name',
			sanitizedInterfaceName,
			'address',
			sanitizedHwAddress,
			'type',
			'bridge'
		],
		capture_output = True,
		text = True
	)

	if proc.returncode != 0:
		hadError = True

	return not hadError

'''
	Deletes a network interface.
	Returns: <success: bool>
'''
def DeleteInterface(interfaceName : str) -> bool:
	hadError = False
	sanitizedInterfaceName = SanitizeInterfaceName(interfaceName)
	
	proc = subprocess.run(
		['ip', 'link', 'del', sanitizedInterfaceName],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError

'''
	Creates an iptables chain on the specified table.
	Returns: <success: bool>
'''
def CreateIptablesChain(chainName : str, table : str = 'filter') -> bool:
	hadError = False
	sanitizedChainName = SanitizeIptablesChainName(chainName)
	table = table.lower()
	
	if table not in ('filter', 'mangle', 'nat'):
		raise Exception(f'{__file__}:{sys._getframe().f_lineno} invalid table: {table}')
	
	proc = subprocess.run(
		['iptables', '-t', table, '-N', sanitizedChainName],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
				
	return not hadError

'''
	Deletes an iptables chain and any rule that references it in a table.
	Returns: <success: bool>
'''
def DeleteIptablesChain(chainName : str, table : str = 'filter') -> bool:
	hadError = False
	table = table.lower()
	sanitizedChainName = SanitizeIptablesChainName(chainName)
	chainTargetPattern = re.compile(rf'-j\s+{re.escape(sanitizedChainName)}\b')
	commandReplacementPattern = re.compile(
		r'^(?P<command>-[AI])(?P<rest>\s+\S+.*?-j\s+\S+)',
		re.MULTILINE
	)
	
	if table not in ('filter', 'mangle', 'nat'):
		raise Exception(f'{__file__}:{sys._getframe().f_lineno} invalid table: {table}')
	
	proc = subprocess.run(
		['iptables', '-t', table, '-F', sanitizedChainName],
		capture_output = True,
		text = True
	)
	
	if proc.returncode == 0:
		proc = subprocess.run(
			['iptables', '-t', table, '-S'],
			capture_output = True,
			text = True
		)
		
		if proc.returncode == 0:
			existingCommands = [rule for rule in proc.stdout.strip().splitlines() if chainTargetPattern.search(rule)]
			deleteCommands = []
			
			for existingCommand in existingCommands:
				matches = [m.expand(r'-D\g<rest>') for m in commandReplacementPattern.finditer(existingCommand)]
				if not matches:
					hadError = True
					continue
				deleteCommands.append(shlex.split(f'iptables -t {table} ' + matches[0]))

			for deleteCommand in deleteCommands:
				delProc = subprocess.run(deleteCommand, capture_output = True, text = True)
				if delProc.returncode != 0:
					hadError = True
				
			proc = subprocess.run(
				['iptables', '-t', table, '-X', sanitizedChainName],
				capture_output = True,
				text = True
			)
			
			if proc.returncode != 0:
				hadError = True
		else:
			hadError = True
	else:
		hadError = True
				
	return not hadError
	
'''
	Gets all iptables rules for a table returned with the specified type: str, list or dict.
	Returns: (success: bool, existingRules: <returnType>)
'''
def GetIptablesRules(table : str = 'filter', returnType = list):
	hadError = False
	table = table.lower()
	existingRules = None
	chainPattern = re.compile(r'^-(?:A|I)\s+(?P<chain>\S+).*', re.MULTILINE)
	
	if table not in ('filter', 'mangle', 'nat'):
		raise Exception(f'{__file__}:{sys._getframe().f_lineno} invalid table: {table}')

	proc = subprocess.run(
		['iptables', '-t', table, '-S'],
		capture_output = True,
		text = True
	)
	
	if proc.returncode == 0:
		if returnType is str:
			existingRules = proc.stdout.strip()
		elif returnType is list:
			existingRules = proc.stdout.strip().splitlines()
		elif returnType is dict:
			existingChains = defaultdict(list)
			for m in chainPattern.finditer(proc.stdout.strip()):
				existingChains[m.group('chain')].append(m.group(0))
			existingRules = dict(existingChains)
		else:
			hadError = True
	else:
		hadError = True
		
	if hadError:
		existingRules = None
		
	return not hadError, existingRules
		
'''
	Gets the one-based iptables rule number for a rule (e.g. for later use with iptables -I.)
	Note: ruleNumber is zero if the rule does not exist.
	Returns: (success: bool, ruleNumber: int)
'''
def GetIptablesRuleNumber(rule : str, table : str = 'filter'):
	hadError = False
	table = table.lower()
	foundRule = False
	ruleNumber = 1
	ruleChain = re.findall(r'^-[AI]\s+(\S+)', rule)
	
	if table not in ('filter', 'mangle', 'nat'):
		raise Exception(f'{__file__}:{sys._getframe().f_lineno} invalid table: {table}')
	
	if len(ruleChain) != 1:
		return False, 0
	
	targetChain = ruleChain[0]
	successGettingRules, existingRules = GetIptablesRules(table, dict)
	
	if successGettingRules and targetChain in existingRules:
		for existingRule in existingRules[targetChain]:
			if rule != existingRule:
				ruleNumber += 1
			else:
				foundRule = True
				break
	else:
		hadError = True
		
	if not foundRule:
		ruleNumber = 0
					
	return not hadError, ruleNumber
	
'''
	Deletes an iptables rule.
	Accepts: '-A ...' and '-I ...' syntax.
	Returns: <success : bool>
'''
def DeleteIptablesRule(rule : str, table : str = 'filter') -> bool:
	hadError = False
	table = table.lower()
	commandReplacementPattern = re.compile(r'^(?P<command>-[AI])(?P<rest>\s+\S+.*?-j\s+\S+)')
	
	if table not in ('filter', 'mangle', 'nat'):
		raise Exception(f'{__file__}:{sys._getframe().f_lineno} invalid table: {table}')
	
	deleteCommands = [
		m.expand(r'-D\g<rest>') for m in commandReplacementPattern.finditer(rule)
	]
	
	if len(deleteCommands) == 0:
		return False
	
	deleteCommand = shlex.split(f'iptables -t {table} ' + deleteCommands[0])
	
	proc = subprocess.run(deleteCommand, capture_output = True, text = True)
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Create an iptables rule.
	Returns <success : bool>
'''
def CreateIptablesRule(rule : str, table : str = 'filter') -> bool:
	hadError = False
	table = table.lower()
	rule = rule.strip()
	
	if table not in ('filter', 'mangle', 'nat'):
		raise Exception(f'{__file__}:{sys._getframe().f_lineno} invalid table: {table}')
	
	proc = subprocess.run(
		shlex.split(f'iptables -t {table} {rule}'),
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
		
	return not hadError
	
'''
	Runs iptables-restore with an ipt file.
	Returns <success: bool>
'''
def RunIptablesRestore(iptFile : str) -> bool:
	hadError = False
	sanitizedIptFile = SanitizeFileName(iptFile, allowSlashes = True)
	
	if not sanitizedIptFile or not os.path.isfile(sanitizedIptFile):
		return False
		
	proc = subprocess.run(
		['iptables-restore', sanitizedIptFile],
		capture_output = True,
		text = True
	)
	
	if proc.returncode != 0:
		hadError = True
	
	return not hadError
