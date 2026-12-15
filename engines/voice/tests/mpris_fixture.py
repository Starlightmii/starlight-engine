"""Private D-Bus protocol fixture. Run only under dbus-run-session with no desktop."""
import os
import threading
import time

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from desktop import access, applications, native, web_playback

DBusGMainLoop(set_as_default=True)
player="org.mpris.MediaPlayer2.Player"
props="org.freedesktop.DBus.Properties"
url="https://example.org/watch?id=demo"


class Player(dbus.service.Object):
    started=None
    plays=0

    @dbus.service.method(props,in_signature="s",out_signature="a{sv}")
    def GetAll(self,interface):
        if interface!=player:
            return dbus.Dictionary({"Identity":"Test Chromium","CanQuit":False},signature="sv")
        return dbus.Dictionary({
            "PlaybackStatus":"Playing" if self.started else "Paused",
            "Position":dbus.Int64((time.monotonic()-self.started)*1e6 if self.started else 0),
            "Rate":dbus.Double(1.0),"CanControl":True,"CanPlay":True,
            "Metadata":dbus.Dictionary({"xesam:url":url,"xesam:title":"Test audio",
                "mpris:trackid":dbus.ObjectPath("/test/one"),"mpris:length":dbus.Int64(20000000)},signature="sv")
        },signature="sv")

    @dbus.service.method(props,in_signature="ss",out_signature="v")
    def Get(self,interface,key):
        return self.GetAll(interface)[key]

    @dbus.service.method(player,in_signature="",out_signature="")
    def Play(self):
        self.plays+=1
        self.started=time.monotonic()


if __name__=="__main__":
    assert os.getenv("STARLIGHT_MPRIS_FIXTURE")=="private-bus"
    bus=dbus.SessionBus()
    busname=dbus.service.BusName("org.mpris.MediaPlayer2.chromium.instance123",bus=bus)
    service=Player(bus,"/org/mpris/MediaPlayer2")
    loop=GLib.MainLoop()
    thread=threading.Thread(target=loop.run,daemon=True)
    thread.start()
    access.mode=lambda:"system"
    applications._env=lambda:dict(os.environ)
    def forbid(*args):
        raise AssertionError("A matching session must never open a browser")
    native.open_web=forbid
    try:
        result=web_playback.play(url,"chrome",cancelled=lambda:False,timeout=3)
        assert result["playback_verified"] and service.plays==1,(result,service.plays)
        print("Matched URL, one Play and advancing position verified.")
    finally:
        loop.quit()
        thread.join(1.0)
