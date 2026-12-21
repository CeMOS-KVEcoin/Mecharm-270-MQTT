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
from pymycobot import MechArm270, PI_PORT, PI_BAUD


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
        GPIO.setmode(GPIO.BCM)
        GPIO.setup(PUMP_PIN_1, GPIO.OUT, initial=GPIO.HIGH)
        GPIO.setup(PUMP_PIN_2, GPIO.OUT, initial=GPIO.HIGH)
        gpio_started = True
        pump_off()

        print("Verbinde mit mechArm 270 Pi: {} @ {}".format(
            args.port, args.baud
        ))
        robot = MechArm270(args.port, args.baud)
        print("Roboterverbindung initialisiert.")

        pygame.init()
        pygame.joystick.init()
        pygame_started = True

        if pygame.joystick.get_count() < 1:
            raise RuntimeError("Kein Gamecontroller gefunden.")

        joystick = pygame.joystick.Joystick(0)
        joystick.init()
        print("Controller erkannt: {}".format(joystick.get_name()))
        print("Steuerung ist GESPERRT. START zum Aktivieren, SELECT zum Stoppen.")
        print("X = Saugen EIN | Kreis = Saugen AUS | STRG+C = Programmende")

        while running:
            pygame.event.pump()

            # Flanken der Tasten erkennen (einmal pro Tastendruck).
            current_buttons = {
                i: joystick.get_button(i)
                for i in range(joystick.get_numbuttons())
            }

            def just_pressed(button):
                return current_buttons.get(button, 0) and not previous_buttons.get(button, 0)

            if just_pressed(BUTTON_START):
                enabled = not enabled
                active_command = None
                stop_jog(robot)
                print("Steuerung {}".format(
                    "AKTIVIERT" if enabled else "GESPERRT"
                ))

            if just_pressed(BUTTON_SELECT):
                enabled = False
                active_command = None
                stop_jog(robot)
                print("STOP: Jog beendet, Steuerung gesperrt.")

            if just_pressed(BUTTON_X):
                pump_on()
                pump_is_on = True
                print("Sauger EIN")

            if just_pressed(BUTTON_CIRCLE):
                pump_off()
                pump_is_on = False
                print("Sauger AUS")

            previous_buttons = current_buttons

            if not enabled:
                time.sleep(LOOP_DELAY)
                continue

            candidates = [
                axis_to_command(joystick.get_axis(AXIS_J1), 1),
                axis_to_command(joystick.get_axis(AXIS_J2), 2),
                axis_to_command(joystick.get_axis(AXIS_J3), 3),
                axis_to_command(joystick.get_axis(AXIS_J4), 4),
            ]

            # L1/R1 und L2/R2 sind digitale Tasten; pro Paar nur eine Richtung.
            if joystick.get_button(BUTTON_L1):
                candidates.append((5, 0, MAX_JOG_SPEED, 1.0))
            elif joystick.get_button(BUTTON_R1):
                candidates.append((5, 1, MAX_JOG_SPEED, 1.0))

            if joystick.get_button(BUTTON_L2):
                candidates.append((6, 0, MAX_JOG_SPEED, 1.0))
            elif joystick.get_button(BUTTON_R2):
                candidates.append((6, 1, MAX_JOG_SPEED, 1.0))

            candidates = [item for item in candidates if item is not None]

            # Die stärkste Eingabe auswählen. Die API-Jogsteuerung wird
            # bewusst nicht mit sechs gleichzeitigen Befehlen überlastet.
            command = max(candidates, key=lambda item: item[3]) if candidates else None

            if command is None:
                if active_command is not None:
                    stop_jog(robot)
                    active_command = None
            else:
                joint_id, direction, speed, _strength = command
                command_key = (joint_id, direction, speed)
                now = time.monotonic()

                if (command_key != active_command or
                        now - last_send_time >= RESEND_INTERVAL):
                    if active_command is not None and command_key[:2] != active_command[:2]:
                        stop_jog(robot)

                    robot.jog_angle(joint_id, direction, speed)
                    active_command = command_key
                    last_send_time = now

            time.sleep(LOOP_DELAY)

    except KeyboardInterrupt:
        print("\nProgramm wird beendet ...")
    except Exception as exc:
        print("FEHLER: {}".format(exc), file=sys.stderr)
        raise
    finally:
        if robot is not None:
            try:
                stop_jog(robot)
            except Exception:
                pass

        if gpio_started:
            try:
                pump_off()
            except Exception:
                pass
            GPIO.cleanup()

        if pygame_started:
            pygame.quit()

        print("Jog gestoppt; Pumpe AUS (sofern GPIO erreichbar).")


if __name__ == "__main__":
    main()
