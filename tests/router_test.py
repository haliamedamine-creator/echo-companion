#!/usr/bin/env python3
"""Unit tests for the zero-lag router, wake-word matcher and camera picker.

Run from the repo root:  python tests/router_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import find_wake, route_intent, _pick_camera  # noqa: E402

ROUTER_CASES = [
    # weather
    ("What is the weather in Vilnius?", "weather"),
    ("will it rain tomorrow", "weather"),
    ("how hot is it", "weather"),
    ("weather", "weather"),
    ("is it raining", "weather"),
    # places
    ("find nearby restaurants", "places"),
    ("any pharmacy near me", "places"),
    ("where is the nearest ATM", "places"),
    ("nearby shops", "places"),
    ("where can I buy groceries", "places"),
    ("recommend a good cafe", "places"),
    ("find a hospital", "places"),
    # vision
    ("what do you see", "vision"),
    ("look at me", "vision"),
    ("how many fingers am I holding", "vision"),
    ("take a photo", "vision"),
    ("use the rear camera and describe what you see", "vision"),
    ("what is in front of you", "vision"),
    # chat (must win over generic question/search patterns)
    ("what is two plus two", "chat"),
    ("what is 12 times 12", "chat"),
    ("hello", "chat"),
    ("what is your name", "chat"),
    ("how are you", "chat"),
    ("tell me a joke", "chat"),
    ("good morning", "chat"),
    # search
    ("what is the capital of Australia", "search"),
    ("latest news about OpenAI", "search"),
    ("who won the world cup", "search"),
    ("tell me about quantum computing", "search"),
    ("search for pizza recipes", "search"),
    ("price of bitcoin", "search"),
    # long-term memory
    ("remember that my favourite food is pizza", "remember"),
    ("remember my name is Amine", "remember"),
    ("my name is Amine", "remember"),
    ("call me Sam", "remember"),
    ("don't forget that I like tea", "remember"),
    ("what do you remember?", "recall"),
    ("what do you remember about my work", "recall"),
    ("what do you know about me", "recall"),
    ("what's my name?", "recall"),
    ("what is my name", "recall"),
    ("who am i", "recall"),
    ("do you remember my favourite food", "recall"),
    ("what did I tell you about my cat", "recall"),
    ("forget everything", "forget"),
    ("forget about my favourite food", "forget"),
    ("clear your memory", "forget"),
    ("delete memory", "forget"),
    # fast deterministic (no LLM)
    ("what time is it", "time"),
    ("what's the time", "time"),
    ("current time", "time"),
    ("what day is it", "date"),
    ("what's the date", "date"),
    ("today's date", "date"),
    ("battery", "battery"),
    ("battery level", "battery"),
    ("how much battery", "battery"),
    ("wifi", "wifi"),
    ("what network", "wifi"),
    ("stop", "stop"),
    ("shut up", "stop"),
    ("be quiet", "stop"),
    ("torch on", "torch"),
    ("turn on flashlight", "torch"),
    ("volume up", "volume"),
    ("volume max", "volume"),
    ("volume 50", "volume"),
    ("volume mute", "volume"),
    ("set brightness high", "brightness"),
    ("brightness full", "brightness"),
    ("brightness 30", "brightness"),
    ("brightness auto", "brightness"),
    # timer / reminder / calc
    ("timer 30 seconds", "timer"),
    ("timer 5 minutes", "timer"),
    ("set timer for 1 minute", "timer"),
    ("remind me to take a break in 10 minutes", "reminder"),
    ("remind me to call mom at 5pm", "reminder"),
    ("set reminder to drink water", "reminder"),
    ("calculate 12 * 12", "calc"),
    ("calculate 15 percent of 200", "calc"),
    ("compute 2 + 2", "calc"),
    # angry (insults -> grumpy reply + RED eyes, deterministic, no LLM)
    ("you are stupid", "angry"),
    ("you're so dumb", "angry"),
    ("you are such an idiot", "angry"),
    ("you're the worst", "angry"),
    ("you are not helpful", "angry"),
    ("you idiot", "angry"),
    ("I hate you", "angry"),
    ("nobody asked", "angry"),
    ("you suck", "angry"),
    ("you're useless", "angry"),
    ("fuck you", "angry"),
    ("screw you", "angry"),
    ("go to hell", "angry"),
    ("I will uninstall you", "angry"),
    # not insults (must not trigger the angry state)
    ("what do you mean", "search"),
    ("you are welcome", "chat"),
    ("i love you", "chat"),
    ("you are amazing", "chat"),
]

WAKE_CASES = [
    ("Echo, what is the weather?", True, "what is the weather?"),
    ("Hey Echo.", True, ""),
    ("echo", True, ""),
    ("Ecko what time is it", True, "what time is it"),
    ("Ecco, turn on the lights", True, "turn on the lights"),
    ("Each person should bring a coat.", False, ""),
    ("Please echo back what I said.", False, ""),
    ("What is the capital of France?", False, ""),
    ("Gecko is a lizard.", False, ""),
]


def main() -> int:
    failed = 0
    for text, expected in ROUTER_CASES:
        got = route_intent(text)
        if got != expected:
            failed += 1
            print(f"FAIL route_intent({text!r}) = {got!r}, expected {expected!r}")
    for text, exp_m, exp_r in WAKE_CASES:
        m, r = find_wake(text, ["echo"])
        if m != exp_m or r.strip(" ?.,!").lower() != exp_r.strip(" ?.,!").lower():
            failed += 1
            print(f"FAIL find_wake({text!r}) = ({m}, {r!r}), expected ({exp_m}, {exp_r!r})")
    cam = {
        "what do you see": (1, "front"),
        "use the rear camera": (0, "rear"),
        "switch to back camera": (0, "rear"),
        "what is behind you": (0, "rear"),
    }
    for text, expected in cam.items():
        if _pick_camera(text) != expected:
            failed += 1
            print(f"FAIL _pick_camera({text!r}) = {_pick_camera(text)}, expected {expected}")
    total = len(ROUTER_CASES) + len(WAKE_CASES) + len(cam)
    print(f"{total - failed}/{total} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
