#!/usr/bin/env python3

'''
	Author Jacob A. Psimos
'''

import os
import sys
import json
import syslog
import subprocess
import signal
import traceback
import ipaddress
import helpers

class Router:
	m_config = None
	
	def __init__(self, configFilePath = None):
		self.m_config = helpers.LoadConfig(configFilePath)
		if self.m_config is None:
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} Failed to load router config.')
			
	def Reset(self):
		# Stop daemons first (and wait for exit), then tear down bridges and disable forwarding.
		# Run every step unconditionally so one failure never skips remaining cleanup.
		okHostapd = self.TeardownHostapd()
		okDnsmasq = self.TeardownDnsmasq()
		okBridges = self.TeardownBridges()
		okFirewalls = self.TeardownFirewalls()
		return okHostapd and okDnsmasq and okBridges and okFirewalls
		
	def Start(self):
		# Apply firewall FIRST (firewall-base.sh matches interfaces by name) so
		# ip_forward and client daemons never run without WAN protection.
		try:
			if not self.SetupBridges():
				raise Exception('SetupBridges failed')
			
			if not self.SetupFirewalls():
				raise Exception('SetupFirewalls failed')
				
			if not self.SetupDnsmasq():
				raise Exception('SetupDnsmasq failed')
				
			if not self.SetupHostapd():
				raise Exception('SetupHostapd failed')
				
			return True
			
		except Exception as startError:
			syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} Start failed: {startError}\n{traceback.format_exc()}')
			try:
				self.Stop()
			except Exception as rollbackError:
				syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} Rollback failed: {rollbackError}')
			return False
		
	def Stop(self):
		# Tear down ALL steps unconditionally and aggregate errors.
		# Daemons stop first (with exit wait) before removing bridge interfaces.
		okHostapd = self.TeardownHostapd()
		okDnsmasq = self.TeardownDnsmasq()
		okBridges = self.TeardownBridges()
		okFirewalls = self.TeardownFirewalls()
		return okHostapd and okDnsmasq and okBridges and okFirewalls
		
	def Restart(self):
		self.Reset()
		return self.Start()
		
	def Reload(self):
		hadError = False
		
		# 1. Reload dnsmasq: SIGHUP does NOT re-read the main -C config file, so
		#    restart dnsmasq whenever the generated config changed (or it isn't running);
		#    otherwise send SIGHUP to reload auxiliary files and clear cache.
		if not self._ReloadDnsmasq():
			hadError = True
			
		# 2. Regenerate hostapd configs atomically and SIGHUP running instances.
		try:
			successRegeneratingHostapdConfig = self.SetupHostapd(onlyGenerateConfig = True)
		except Exception as hostapdConfError:
			syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} hostapd config reload error: {hostapdConfError}')
			successRegeneratingHostapdConfig = False
			hadError = True
			
		if successRegeneratingHostapdConfig:
			for hostapdInstanceName, hostapdCfg in self.m_config.get('hostapd', {}).items():
				if hostapdCfg.get('enable', True) is False:
					continue
					
				hostapdPidFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'hostapd-{hostapdInstanceName}.pid'))
				hostapdPid = helpers.GetPidFile(hostapdPidFilePath, deletePidfile = False)
				
				if hostapdPid is not None and helpers.PidMatchesComm(hostapdPid, 'hostapd'):
					try:
						os.kill(hostapdPid, signal.SIGHUP)
					except Exception as killError:
						syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} SIGHUP hostapd ({hostapdInstanceName}) failed: {killError}')
						hadError = True
				else:
					hadError = True
					
		# 3. Re-apply firewall atomically via self.SetupFirewalls() (never flush WAN to ACCEPT).
		try:
			if not self.SetupFirewalls():
				hadError = True
		except Exception as fwError:
			syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} Firewall reload error: {fwError}')
			hadError = True
			
		return not hadError
		
	def _GetWanInterfaceName(self):
		fwCfg = self.m_config.get('firewall', {})
		if 'wan-interface' in fwCfg:
			return helpers.SanitizeInterfaceName(fwCfg['wan-interface'])
		for ifName, ifCfg in self.m_config.get('interfaces', {}).items():
			if ifCfg.get('type', '').lower() == 'wan':
				return helpers.SanitizeInterfaceName(ifName)
		return None
		
	def SetupFirewalls(self):
		hadError = False
		fwCfg = self.m_config.get('firewall', {})
		
		# Check enable early before validating or dereferencing other keys.
		if fwCfg.get('enable', True) is False:
			return True
			
		bridgeInterfaceName = helpers.SanitizeInterfaceName(fwCfg['bridge-interface'])
		wanInterfaceName = helpers.SanitizeInterfaceName(fwCfg['wan-interface'])
		bridgeCfg = self.m_config['interfaces'][bridgeInterfaceName]
		wanCfg = self.m_config['interfaces'][wanInterfaceName]
		
		if bridgeCfg.get('type') != 'bridge':
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} bridge-interface {bridgeInterfaceName} is not bridge type in the config.')
			
		if wanCfg.get('type') != 'wan':
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} wan-interface {wanInterfaceName} is not wan type in the config.')
			
		bridgeIpAddress = helpers.SanitizeIpAddress(bridgeCfg['address'])
		if bridgeIpAddress is None:
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} Invalid IP address for bridge interface {bridgeInterfaceName}.')
			
		bridgeIpNetwork = str(ipaddress.ip_network(f"{bridgeIpAddress}/{bridgeCfg['subnet']}", strict = False))
		externalScriptPath = helpers.SanitizeFileName(fwCfg['external-script'], allowSlashes = True)
		
		if not externalScriptPath or not os.path.isfile(externalScriptPath):
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} external-script {externalScriptPath} does not exist.')
			
		cmd = [
			externalScriptPath,
			'--wan', wanInterfaceName,
			'--lan', bridgeInterfaceName,
			'--lan-net', bridgeIpNetwork
		]
		
		if fwCfg.get('ipv6', False) is True:
			cmd.append('--ipv6')
			
		if fwCfg.get('allow-lan-ssh', False) is True:
			cmd.append('--allow-lan-ssh')
			
		proc = subprocess.run(cmd, capture_output = True, text = True)
		
		if proc.returncode != 0:
			syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} firewall script failed (rc={proc.returncode}): {proc.stderr or proc.stdout}')
			hadError = True
			
		return not hadError

	def SetupBridges(self):
		hadError = False
		exceptionMessage = ''
		
		for interfaceName, ifCfg in self.m_config.get('interfaces', {}).items():
			if ifCfg.get('type') != 'bridge':
				continue
				
			if ifCfg.get('enable', True) is False:
				continue
				
			bridgeInterfaceName = helpers.SanitizeInterfaceName(interfaceName)
			rawHwAddress = ifCfg['hwaddr']
			rawIpAddress = ifCfg['address']
			rawBroadcastAddress = ifCfg['broadcast']
			bridgeSubnet = str(ifCfg['subnet']).strip()
			bridgeMetric = int(ifCfg['metric'])
			bridgeStp = ifCfg.get('stp', False) is True
			
			# Validate all parameters BEFORE touching any network interface.
			if not helpers.IsValidHwAddress(rawHwAddress):
				raise Exception(f'{__file__}:{sys._getframe().f_lineno} Invalid HW address for bridge interface {bridgeInterfaceName}.')
				
			if not helpers.IsValidIpAddress(rawIpAddress):
				raise Exception(f'{__file__}:{sys._getframe().f_lineno} Invalid IP address for bridge interface {bridgeInterfaceName}.')
				
			if not helpers.IsValidIpAddress(rawBroadcastAddress):
				raise Exception(f'{__file__}:{sys._getframe().f_lineno} Invalid broadcast address for bridge interface {bridgeInterfaceName}.')
				
			if not bridgeSubnet.isdigit() or not (0 <= int(bridgeSubnet) <= 32):
				raise Exception(f'{__file__}:{sys._getframe().f_lineno} Invalid subnet prefix "{bridgeSubnet}" for bridge interface {bridgeInterfaceName}.')
				
			bridgeHwAddress = helpers.SanitizeHwAddress(rawHwAddress)
			bridgeIpAddress = helpers.SanitizeIpAddress(rawIpAddress)
			bridgeBroadcastAddress = helpers.SanitizeIpAddress(rawBroadcastAddress)
			
			# If bridge already exists, flush IPs first then delete it.
			if helpers.InterfaceExists(bridgeInterfaceName):
				if not helpers.FlushIpAddresses(bridgeInterfaceName) or not helpers.DeleteInterface(bridgeInterfaceName):
					hadError = True
					exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error deleting existing bridge interface {bridgeInterfaceName}\n'
					raise Exception(exceptionMessage)
					
			# ALWAYS create the bridge interface (not elif).
			if not helpers.CreateBridgeInterface(bridgeInterfaceName, bridgeHwAddress):
				hadError = True
				exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error creating bridge interface {bridgeInterfaceName}\n'
				raise Exception(exceptionMessage)
				
			if not helpers.AddIpAddress(bridgeInterfaceName, bridgeIpAddress, int(bridgeSubnet), bridgeBroadcastAddress, bridgeMetric):
				hadError = True
				exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error adding ip address to {bridgeInterfaceName}\n'
				
			if not hadError and not helpers.InterfaceDown(bridgeInterfaceName):
				hadError = True
				exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error setting interface down: {bridgeInterfaceName}\n'
				
			if hadError:
				raise Exception(exceptionMessage)
				
			# Add LAN bridge slaves; leave WiFi interfaces for hostapd.
			for configInterfaceName in ifCfg.get('interfaces', []):
				slaveCfg = self.m_config['interfaces'].get(configInterfaceName, {})
				if slaveCfg.get('type') != 'lan':
					continue
					
				sanitizedSlave = helpers.SanitizeInterfaceName(configInterfaceName)
				if not helpers.InterfaceExists(sanitizedSlave):
					syslog.syslog(syslog.LOG_WARNING, f'{__file__}:{sys._getframe().f_lineno} Configured LAN slave {sanitizedSlave} does not exist; skipping.')
					continue
					
				if not hadError and not helpers.InterfaceDown(sanitizedSlave):
					hadError = True
					exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error setting interface down: {sanitizedSlave}\n'
					
				if not hadError and not helpers.BridgeInterface(sanitizedSlave, bridgeInterfaceName):
					hadError = True
					exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error adding interface {sanitizedSlave} to bridge {bridgeInterfaceName}\n'
					
				if not hadError and not helpers.InterfaceUp(sanitizedSlave):
					hadError = True
					exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error setting interface up: {sanitizedSlave}\n'
					
			# Bring bridge up, honor configured STP setting, and enable IPv4 forwarding.
			if not hadError and not helpers.InterfaceUp(bridgeInterfaceName):
				hadError = True
				exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error setting bridge up: {bridgeInterfaceName}\n'
				
			if not hadError and not helpers.SetBridgeSTP(bridgeInterfaceName, enableStp = bridgeStp):
				hadError = True
				exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error setting bridge stp on {bridgeInterfaceName}\n'
				
			if not hadError and not helpers.SetIPv4Forwarding(enableForwarding = True):
				hadError = True
				exceptionMessage += f'{__file__}:{sys._getframe().f_lineno} error setting ipv4 forwarding\n'
				
			if hadError:
				raise Exception(exceptionMessage)
		
		return not hadError
		
	def _BuildDnsmasqConfig(self, dnsmasqInstanceName, cfg):
		dnsmasqConf = []
		dnsmasqInterface = helpers.SanitizeInterfaceName(cfg['interface'])
		dnsmasqAddress = helpers.SanitizeIpAddress(cfg['address'])
		dnsmasqDhcpBegin = helpers.SanitizeIpAddress(cfg['dhcp-begin'])
		dnsmasqDhcpEnd = helpers.SanitizeIpAddress(cfg['dhcp-end'])
		dnsmasqLease = str(cfg['lease']).strip()
		hostName = helpers.GetHostName()
		
		if dnsmasqAddress is None or dnsmasqDhcpBegin is None or dnsmasqDhcpEnd is None:
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} Invalid IP Address(es) for dnsmasq instance {dnsmasqInstanceName}.')
			
		if not helpers.InterfaceExists(dnsmasqInterface):
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} Interface {dnsmasqInterface} does not exist.')
			
		dnsmasqConf.append(('interface', dnsmasqInterface))
		dnsmasqConf.append(('bind-interfaces', ''))
		
		wanIf = self._GetWanInterfaceName()
		if wanIf:
			dnsmasqConf.append(('no-dhcp-interface', wanIf))
			
		dnsmasqConf.append(('dhcp-option', f'option:router,{dnsmasqAddress}'))
		dnsmasqConf.append(('dhcp-range', f'{dnsmasqDhcpBegin},{dnsmasqDhcpEnd},{dnsmasqLease}'))
		dnsmasqConf.append(('dhcp-option', f'option:dns-server,{dnsmasqAddress}'))
		dnsmasqConf.append(('listen-address', dnsmasqAddress))
		
		if 'domain' in cfg:
			domain = cfg['domain']
			dnsmasqConf.append(('domain', domain))
			dnsmasqConf.append(('local', '/' + domain + '/'))
			dnsmasqConf.append(('dhcp-option', 'option:domain-name,' + domain))
			dnsmasqConf.append(('dhcp-option', 'option:domain-search,' + domain))
			dnsmasqConf.append(('host-record', f'{hostName},{hostName}.{domain},{dnsmasqAddress}'))
			dnsmasqConf.append(('expand-hosts', ''))
			dnsmasqConf.append(('domain-needed', ''))
			
		dnsmasqConfContents = ''
		for dnsmasqConfOption, dnsmasqConfValue in dnsmasqConf:
			if len(dnsmasqConfValue) > 0:
				dnsmasqConfContents += f'{dnsmasqConfOption}={dnsmasqConfValue}\n'
			else:
				dnsmasqConfContents += f'{dnsmasqConfOption}\n'
				
		if 'append' in cfg:
			sanitizedAppendFilePath = helpers.SanitizeFileName(cfg['append'], allowSlashes = True)
			with open(sanitizedAppendFilePath, 'r', encoding = 'utf-8') as dnsmasqAppendFile:
				dnsmasqConfContents += dnsmasqAppendFile.read()
				
		return dnsmasqConfContents
		
	def _WriteAndTestDnsmasqConfig(self, confFilePath, confContents):
		tmpFilePath = confFilePath + '.tmp'
		with open(tmpFilePath, 'w', encoding = 'utf-8') as tmpFile:
			tmpFile.write(confContents)
			
		proc = subprocess.run(
			[
				'dnsmasq',
				'-g',
				'router',
				'--test',
				'-C',
				tmpFilePath
			],
			capture_output = True,
			text = True
		)
		
		if proc.returncode != 0:
			try:
				os.unlink(tmpFilePath)
			except OSError:
				pass
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} dnsmasq conf is invalid: {proc.stderr or proc.stdout}')
			
		os.replace(tmpFilePath, confFilePath)
		
	def _StartDnsmasqProcess(self, confFilePath, pidFilePath):
		proc = subprocess.run(
			[
				'dnsmasq',
				'-g',
				'router',
				'-x',
				pidFilePath,
				'-C',
				confFilePath
			],
			capture_output = True,
			text = True
		)
		
		if proc.returncode != 0:
			raise Exception(f'{__file__}:{sys._getframe().f_lineno} dnsmasq exited with returncode={proc.returncode}: {proc.stderr or proc.stdout}')
			
		return True
		
	def _ReloadDnsmasq(self):
		hadError = False
		
		for dnsmasqInstanceName, cfg in self.m_config.get('dnsmasq', {}).items():
			if cfg.get('enable', True) is False:
				continue
				
			dnsmasqConfFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'dnsmasq-{dnsmasqInstanceName}.conf'))
			dnsmasqPidFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'dnsmasq-{dnsmasqInstanceName}.pid'))
			
			try:
				oldConf = None
				if os.path.isfile(dnsmasqConfFilePath):
					with open(dnsmasqConfFilePath, 'r', encoding = 'utf-8') as f:
						oldConf = f.read()
						
				newConf = self._BuildDnsmasqConfig(dnsmasqInstanceName, cfg)
				self._WriteAndTestDnsmasqConfig(dnsmasqConfFilePath, newConf)
				
				pid = helpers.GetPidFile(dnsmasqPidFilePath, deletePidfile = False)
				if oldConf == newConf and pid is not None and helpers.PidMatchesComm(pid, 'dnsmasq'):
					os.kill(pid, signal.SIGHUP)
				else:
					if pid is not None:
						helpers.StopPidAndWait(pid, 'dnsmasq', pidFile = dnsmasqPidFilePath, timeout = 3.0)
					self._StartDnsmasqProcess(dnsmasqConfFilePath, dnsmasqPidFilePath)
			except Exception as reloadError:
				syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} dnsmasq reload ({dnsmasqInstanceName}) failed: {reloadError}')
				hadError = True
				
		return not hadError
	
	def SetupDnsmasq(self, onlyGenerateConfig = False):
		hadError = False
		
		for dnsmasqInstanceName, cfg in self.m_config.get('dnsmasq', {}).items():
			if cfg.get('enable', True) is False:
				continue
				
			dnsmasqConfFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'dnsmasq-{dnsmasqInstanceName}.conf'))
			dnsmasqPidFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'dnsmasq-{dnsmasqInstanceName}.pid'))
			
			dnsmasqConfContents = self._BuildDnsmasqConfig(dnsmasqInstanceName, cfg)
			self._WriteAndTestDnsmasqConfig(dnsmasqConfFilePath, dnsmasqConfContents)
			
			if not onlyGenerateConfig:
				self._StartDnsmasqProcess(dnsmasqConfFilePath, dnsmasqPidFilePath)

		return not hadError
		
	def SetupHostapd(self, onlyGenerateConfig = False):
		hadError = False
		ranRfkillUnblock = False
		
		for hostapdInstanceName, cfg in self.m_config.get('hostapd', {}).items():
			if cfg.get('enable', True) is False:
				continue
				
			hostapdConfFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'hostapd-{hostapdInstanceName}.conf'))
			hostapdPidFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'hostapd-{hostapdInstanceName}.pid'))
			hostapdConfContents = ''
			hostapdConf = []
			
			if 'interface' in cfg:
				sanitizedIf = helpers.SanitizeInterfaceName(cfg['interface'])
				if helpers.InterfaceExists(sanitizedIf):
					hostapdConf.append(('interface', sanitizedIf))
				else:
					raise Exception(f'{__file__}:{sys._getframe().f_lineno} Hostapd interface {sanitizedIf} does not exist.')
					
			if 'bssid' in cfg:
				if not helpers.IsValidHwAddress(cfg['bssid']):
					raise Exception(f'{__file__}:{sys._getframe().f_lineno} Invalid BSSID "{cfg["bssid"]}" for hostapd instance {hostapdInstanceName}.')
				hostapdConfContents += 'bssid=' + helpers.SanitizeHwAddress(cfg['bssid']) + '\n'
					
			if 'bridge' in cfg:
				sanitizedBridge = helpers.SanitizeInterfaceName(cfg['bridge'])
				if helpers.InterfaceExists(sanitizedBridge):
					hostapdConf.append(('bridge', sanitizedBridge))
				else:
					raise Exception(f'{__file__}:{sys._getframe().f_lineno} Hostapd bridge interface {sanitizedBridge} does not exist.')
			
			for hostapdConfOption, hostapdConfValue in hostapdConf:
				if len(hostapdConfValue) > 0:
					hostapdConfContents += f'{hostapdConfOption}={hostapdConfValue}\n'
				else:
					hostapdConfContents += f'{hostapdConfOption}\n'
					
			if 'append' in cfg:
				sanitizedAppendFilePath = helpers.SanitizeFileName(cfg['append'], allowSlashes = True)
				with open(sanitizedAppendFilePath, 'r', encoding = 'utf-8') as hostapdAppendFile:
					hostapdConfContents += hostapdAppendFile.read()
				
			# Write hostapd config atomically with 0640 permissions (contains WPA passphrases).
			tmpConfPath = hostapdConfFilePath + '.tmp'
			fd = os.open(tmpConfPath, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
			try:
				os.fchmod(fd, 0o640)
				with os.fdopen(fd, 'w', encoding = 'utf-8') as hostapdConfFile:
					hostapdConfFile.write(hostapdConfContents)
			except Exception:
				try:
					os.unlink(tmpConfPath)
				except OSError:
					pass
				raise
			os.replace(tmpConfPath, hostapdConfFilePath)
				
			if not onlyGenerateConfig:
				if not ranRfkillUnblock:
					if helpers.RunRfkill(unblockAll = True):
						ranRfkillUnblock = True
					else:
						raise Exception(f'{__file__}:{sys._getframe().f_lineno} rfkill unblock wifi failed.')
				
				proc = subprocess.run(
					[
						'hostapd',
						'-t',
						'-B',
						'-P',
						hostapdPidFilePath,
						hostapdConfFilePath
					],
					capture_output = True,
					text = True
				)
				
				if proc.returncode != 0:
					raise Exception(f'{__file__}:{sys._getframe().f_lineno} hostapd exited with returncode={proc.returncode}\n{proc.stdout}\n{proc.stderr}')

		return not hadError
		
	def TeardownFirewalls(self):
		# Do NOT call firewall-base.sh --flush: --flush sets INPUT/FORWARD to ACCEPT,
		# which would expose the live NetworkManager-managed WAN interface to the internet.
		# Instead, disable IPv4 forwarding and leave the WAN-drop baseline ruleset active.
		if not helpers.SetIPv4Forwarding(enableForwarding = False):
			syslog.syslog(syslog.LOG_ERR, f'{__file__}:{sys._getframe().f_lineno} error disabling ipv4 forwarding during firewall teardown.')
			return False
			
		return True
		
	def TeardownBridges(self):
		hadError = False
		
		if not helpers.SetIPv4Forwarding(enableForwarding = False):
			hadError = True
		
		for interfaceName, ifCfg in self.m_config.get('interfaces', {}).items():
			if ifCfg.get('type') != 'bridge':
				continue
				
			if ifCfg.get('enable', True) is False:
				continue
				
			bridgeInterfaceName = helpers.SanitizeInterfaceName(interfaceName)
			bridgeHwAddress = helpers.SanitizeHwAddress(ifCfg['hwaddr'])
			
			if helpers.InterfaceExists(bridgeInterfaceName, bridgeHwAddress):
				for configInterfaceName in ifCfg.get('interfaces', []):
					slaveCfg = self.m_config['interfaces'].get(configInterfaceName, {})
					if slaveCfg.get('type') != 'lan':
						continue
						
					sanitizedSlave = helpers.SanitizeInterfaceName(configInterfaceName)
					if helpers.InterfaceExists(sanitizedSlave):
						helpers.FlushIpAddresses(sanitizedSlave)
						helpers.InterfaceDown(sanitizedSlave)
						helpers.UnbridgeInterface(sanitizedSlave)
						
				if not helpers.FlushIpAddresses(bridgeInterfaceName):
					hadError = True
				if not helpers.DeleteInterface(bridgeInterfaceName):
					hadError = True
					
		return not hadError
		
	def TeardownDnsmasq(self):
		hadError = False

		for dnsmasqInstanceName in self.m_config.get('dnsmasq', {}):
			dnsmasqConfFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'dnsmasq-{dnsmasqInstanceName}.conf'))
			dnsmasqPidFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'dnsmasq-{dnsmasqInstanceName}.pid'))
			dnsmasqPid = helpers.GetPidFile(dnsmasqPidFilePath, deletePidfile = False)
			
			if dnsmasqPid is not None:
				if not helpers.StopPidAndWait(dnsmasqPid, 'dnsmasq', pidFile = dnsmasqPidFilePath, timeout = 3.0):
					hadError = True
			elif os.path.isfile(dnsmasqPidFilePath):
				try:
					os.unlink(dnsmasqPidFilePath)
				except OSError:
					hadError = True
				
			if os.path.isfile(dnsmasqConfFilePath):
				try:
					os.unlink(dnsmasqConfFilePath)
				except OSError:
					hadError = True
				
		return not hadError
		
	def TeardownHostapd(self, stopOnError = False):
		hadError = False

		for hostapdInstanceName in self.m_config.get('hostapd', {}):
			hostapdConfFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'hostapd-{hostapdInstanceName}.conf'))
			hostapdPidFilePath = os.path.join('/run/router', helpers.SanitizeFileName(f'hostapd-{hostapdInstanceName}.pid'))
			hostapdPid = helpers.GetPidFile(hostapdPidFilePath, deletePidfile = False)
			
			if hostapdPid is not None:
				if not helpers.StopPidAndWait(hostapdPid, 'hostapd', pidFile = hostapdPidFilePath, timeout = 3.0):
					hadError = True
			elif os.path.isfile(hostapdPidFilePath):
				try:
					os.unlink(hostapdPidFilePath)
				except OSError:
					hadError = True
	
			if os.path.isfile(hostapdConfFilePath):
				try:
					os.unlink(hostapdConfFilePath)
				except OSError:
					hadError = True
				
		if not helpers.RunRfkill(unblockAll = False):
			hadError = True
				
		return not hadError
