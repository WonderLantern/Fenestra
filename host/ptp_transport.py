"""Select a native host transport; imports never access a device."""
import os
import sys
from ptp_contract import check_profile


def open_native_transport(profile='auto',*,serial=None,device_index=None,
                          timeout_ms=5000,detach_kernel_driver=False):
    check_profile(profile)
    if sys.platform=='win32':
        from ptp_wpd import WpdPtp
        return WpdPtp(profile=profile,serial=serial,device_index=device_index)
    if sys.platform.startswith('linux') or sys.platform=='darwin':
        from ptp_usb import UsbPtp
        return UsbPtp(timeout_ms=timeout_ms,profile=profile,serial=serial,
                      device_index=device_index,detach_kernel_driver=detach_kernel_driver)
    raise RuntimeError('Fenestra PTP hosts supported: Windows WPD, Linux or macOS PyUSB/libusb')


def open_transport(*,serial=None,device_index=None,timeout_ms=None,detach_kernel_driver=None):
    profile=check_profile(os.environ.get('FENESTRA_PTP_PROFILE','auto'))
    config=os.environ.get('FENESTRA_PTP_PROCESS_CONFIG')
    if config:
        from ptp_process import ProcessPtp
        return ProcessPtp.from_config(config,profile)
    if serial is None:
        serial=os.environ.get('FENESTRA_PTP_SERIAL') or None
    if device_index is None and os.environ.get('FENESTRA_PTP_DEVICE_INDEX'):
        device_index=int(os.environ['FENESTRA_PTP_DEVICE_INDEX'])
    if timeout_ms is None:
        timeout_ms=int(os.environ.get('FENESTRA_PTP_TIMEOUT_MS','5000'))
    if detach_kernel_driver is None:
        detach_kernel_driver=os.environ.get('FENESTRA_PTP_DETACH_KERNEL')=='1'
    return open_native_transport(profile,serial=serial,device_index=device_index,
                                 timeout_ms=timeout_ms,detach_kernel_driver=detach_kernel_driver)
