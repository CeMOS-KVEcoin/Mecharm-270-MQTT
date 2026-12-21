#!/usr/bin/env python3
"""
PS3-Controller-Steuerung für Elephant Robotics mechArm 270 Pi.

Belegung:
  Linker Stick links/rechts  -> Gelenk 1
  Linker Stick hoch/runter   -> Gelenk 2
  Rechter Stick hoch/runter  -> Gelenk 3
  Rechter Stick links/rechts-> Gelenk 4
  L1 / R1                    -> Gelenk 5
  L2 / R2                    -> Gelenk 6
  X                          -> Saugen EIN
  Kreis                      -> Saugen AUS
  START                      -> Steuerung aktivieren/deaktivieren
  SELECT                     -> Jog stoppen und Steuerung deaktivieren

Wichtig:
- Startet absichtlich deaktiviert. START einmal drücken, um freizugeben.
- SELECT ist KEIN hardwaremäßiger Not-Aus.
- Es wird jeweils nur EIN Gelenk gleichzeitig gejoggt. Bei mehreren Eingaben
  gewinnt die Eingabe mit dem größten Ausschlag.
- Vor dem Betrieb Arm freiräumen und Geschwindigkeit zunächst niedrig halten.
"""

import os
import sys
import time
import argparse

import pygame
import RPi.GPIO as GPIO
from pymycobot.mecharm import MechArm270


# ---------- Konfiguration ----------
DEFAULT_PORT = "/dev/ttyAMA0"
DEFAULT_BAUD = 1_000_000

PUMP_PIN_1 = 20
PUMP_PIN_2 = 21

DEADZONE = 0.18
MAX_JOG_SPEED = 30       # bewusst konservativ; Bereich der API: 0..100
MIN_JOG_SPEED = 10
LOOP_DELAY = 0.04
RESEND_INTERVAL = 0.25   # erneuert den Jog-Befehl bei geänderter Auslenkung
SPEED_STEP = 5           # verhindert unnötig viele serielle Befehle

# Pygame-Achsenzuordnung laut deinem Test
AXIS_J1 = 0              # linker Stick links/rechts
AXIS_J2 = 1              # linker Stick hoch/runter
AXIS_J3 = 4              # rechter Stick hoch/runter
AXIS_J4 = 3              # rechter Stick links/rechts

# Buttons laut deinem Test
BUTTON_X = 0
BUTTON_CIRCLE = 1
BUTTON_L1 = 4
BUTTON_R1 = 5
BUTTON_L2 = 6
BUTTON_R2 = 7
BUTTON_SELECT = 8
BUTTON_START = 9


def clamp(value, low, high):
    return max(low, min(high, value))


def axis_to_command(value, joint_id):
    """Erzeugt (Gelenk, Richtung, Geschwindigkeit, Stärke) aus einem Stick."""
    magnitude = abs(value)
    if magnitude <= DEADZONE:
        return None

    # Pygame: negativ = oben/links, positiv = unten/rechts.
    # Elephant API: 0 = Winkel verringern, 1 = Winkel erhöhen.
    direction = 1 if value > 0 else 0
    scaled = (magnitude - DEADZONE) / (1.0 - DEADZONE)
    speed = int(MIN_JOG_SPEED + scaled * (MAX_JOG_SPEED - MIN_JOG_SPEED))
    speed = int(round(speed / SPEED_STEP) * SPEED_STEP)
    speed = clamp(speed, MIN_JOG_SPEED, MAX_JOG_SPEED)
    return (joint_id, direction, speed, magnitude)


def stop_jog(robot):
    """Stoppt eine laufende Jog-Bewegung."""
    try:
        robot.jog_stop()
    except AttributeError:
        # Fallback für ältere pymycobot-Versionen
        robot.stop()


def pump_off():
    # Elephant Robotics dokumentiert HIGH/HIGH als Pumpe AUS.
    GPIO.output(PUMP_PIN_1, GPIO.HIGH)
    GPIO.output(PUMP_PIN_2, GPIO.HIGH)


def pump_on():
    # Elephant Robotics dokumentiert LOW/LOW als Pumpe EIN.
    GPIO.output(PUMP_PIN_1, GPIO.LOW)
    GPIO.output(PUMP_PIN_2, GPIO.LOW)


def main():
    parser = argparse.ArgumentParser(
        description="PS3-Gamepad für mechArm 270 Pi"
    )
    parser.add_argument("--port", default=DEFAULT_PORT,
                        help="Serieller Port (Standard: %(default)s)")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD,
                        help="Baudrate (Standard: %(default)s)")
    args = parser.parse_args()

    robot = None
    pygame_started = False
    gpio_started = False
    pump_is_on = False
    enabled = False
    running = True
    previous_buttons = {}
    active_command = None
    last_send_time = 0.0

    try:
        print("Initialisiere GPIO ...")