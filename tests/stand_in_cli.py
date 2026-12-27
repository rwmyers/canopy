"""Stands in for the chat's CLI in tests, with fixed answers. It talks to canopy's tools the
way a real one does: it starts the server named in --mcp-config and speaks MCP to it."""

import argparse
import json
import os
import subprocess
import sys
import time


class Client:
    def __init__(self, config):
        (name, server), = json.load(open(config))["mcpServers"].items()
        assert name == "canopy"
        self.process = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.count = 0
        self.request("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "stand-in", "version": "1"})
        self.process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')

    def request(self, method, **params):
        self.count += 1
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.count, "method": method, "params": params}) + "\n")
        self.process.stdin.flush()
        answer = json.loads(self.process.stdout.readline())
        assert answer["id"] == self.count and "error" not in answer, answer
        return answer["result"]

    def tool(self, name, **arguments):
        result = self.request("tools/call", name=name, arguments=arguments)
        return result["content"][0]["text"], result["isError"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mcp-config", required=True)
    parser.add_argument("--resume")
    args = parser.parse_args()
    message = sys.stdin.read()
    if message == "fail":
        sys.exit("no credit left")
    if message == "wait":
        time.sleep(60)
    client = Client(args.mcp_config)
    if message == "show only what touches the heater":
        found, _ = client.tool("find_items", query="Heater", kinds=["class"])
        heater = json.loads(found)["items"][0]["id"]
        _, failed = client.tool("propose_filter", near={"item": heater, "steps": 1}, hide_links=["calls"], hide_certainty=["unknown"])
        answer = f"Showing {heater} and its direct neighbors."
        assert not failed
    elif message == "hide the methods":
        client.tool("propose_filter", kinds=["class", "field"], keep_current=True)
        answer = "Methods are hidden."
    elif message == "report":
        answer = json.dumps({"folder": os.listdir(), "resume": args.resume, "tools": [t["name"] for t in client.request("tools/list")["tools"]]})
    else:
        answer = f"You said: {message}"
    client.process.stdin.close()
    client.process.wait(5)
    print(json.dumps({"type": "result", "is_error": False, "result": answer, "session_id": "stand-in-1"}))


main()
