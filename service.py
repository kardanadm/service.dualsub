import xbmc
import xbmcaddon
import xbmcgui
from default import DualSubController, log, restore_kodi_subtitle_settings


class DualSubPlayer(xbmc.Player):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def onAVStarted(self):
        log('onAVStarted triggered -> scheduling scan in 1.5s')
        self.controller.reset_session(delay_sec=1.5)

    def onPlayBackStopped(self):
        self.controller.cleanup_playback()

    def onPlayBackEnded(self):
        self.controller.cleanup_playback()


if __name__ == '__main__':
    log('DualSub v2.4.0 service started')
    # Restore any Kodi subtitle setting backup left over from a previous session
    restore_kodi_subtitle_settings()

    ctrl = DualSubController()
    player = DualSubPlayer(ctrl)
    monitor = xbmc.Monitor()
    win = xbmcgui.Window(10000)
    last_force_token = win.getProperty('DualSub.ForceRefresh')

    while not monitor.abortRequested():
        if monitor.waitForAbort(1.5):
            break
        if player.isPlayingVideo() and xbmcaddon.Addon().getSetting('auto_enable') == 'true':
            try:
                token = win.getProperty('DualSub.ForceRefresh')
                force_now = bool(token and token != last_force_token)
                if force_now:
                    last_force_token = token
                    ctrl.reset_session(delay_sec=0.0)
                ctrl.process_current_video(player, force=force_now)
            except Exception as exc:
                log(f'Service loop error: {exc}', xbmc.LOGERROR)

    ctrl.cleanup_playback()
