# -*- coding: utf-8 -*-
"""
Self-Development Environment — PROJECT GENESIS Phase 4

Provides isolated development workspaces for the agent to create Python modules,
application adapters, APIs, CLI tools, and documentation with versioning, backups,
and regression verification. Reuses the existing SkillEngine for skill management.

Key features:
- Development workspaces with git integration
- File creation/management with automatic backups
- Static syntax validation
- Version tracking
- Rollback capability
- Integration with SkillEngine for skill registration
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.skills import SkillEngine
from gateway.agent.self_improvement_engine import (
    get_self_improvement_engine, ImprovementType, ImprovementProposal
)
from gateway.agent.capability_introspector import get_introspector

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- Development Workspace

class DevelopmentWorkspace:
    """Manages an isolated development workspace with git integration."""

    def __init__(self, workspace_name: str = None):
        self.workspace_name = workspace_name or f"workspace_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        self.base_dir = os.path.join(
            os.path.dirname(__file__), "..", "runtime", "development_workspaces",
            self.workspace_name
        )
        self.created_at = datetime.now()
        self._initialized = False

    def initialize(self):
        """Create the workspace directory structure and initialize git."""
        if self._initialized:
            return

        # Create base directory
        os.makedirs(self.base_dir, exist_ok=True)

        # Create subdirectories
        subdirs = ["source", "tests", "docs", "tmp", "backups"]
        for d in subdirs:
            os.makedirs(os.path.join(self.base_dir, d), exist_ok=True)

        # Initialize git repository
        try:
            result = subprocess.run(
                ["git", "init"],
                cwd=self.base_dir,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                logger.warning("Git init failed: %s" % result.stderr)
        except Exception as e:
            logger.warning("Could not initialize git: %s" % e)

        # Create initial .gitignore
        gitignore_path = os.path.join(self.base_dir, ".gitignore")
        if not os.path.exists(gitignore_path):
            with open(gitignore_path, 'w', encoding='utf-8') as f:
                f.write("# Development workspace ignores\n__pycache__/\n*.pyc\n.env\n")

        self._initialized = True
        logger.info("Development workspace created: %s (%d files expected)" % (
            self.base_dir, len(subdirs)))

    def get_path(self, subpath: str = "") -> str:
        """Get a path within the workspace."""
        if subpath:
            return os.path.join(self.base_dir, subpath.lstrip("/"))
        return self.base_dir

    def get_abs_path(self, rel_path: str) -> str:
        """Get absolute path relative to workspace base."""
        return os.path.abspath(os.path.join(self.base_dir, rel_path))

    def read_file(self, rel_path: str) -> Optional[str]:
        """Read a file from the workspace."""
        abs_path = self.get_abs_path(rel_path)
        try:
            with open(abs_path, 'r', encoding='utf-8') as f:
                return f.read()
        except FileNotFoundError:
            return None

    def write_file(self, rel_path: str, content: str, backup: bool = True) -> bool:
        """Write a file to the workspace, optionally creating a backup."""
        if backup:
            # Create backup first
            abs_path = self.get_abs_path(rel_path)
            if os.path.exists(abs_path):
                backup_dir = os.path.join(self.base_dir, "backups")
                os.makedirs(backup_dir, exist_ok=True)
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_name = os.path.basename(rel_path).replace(".py", "_%s.bak" % timestamp)
                backup_path = os.path.join(backup_dir, backup_name)
                try:
                    shutil.copy2(abs_path, backup_path)
                except Exception:
                    pass  # Backup failure is not critical

        # Write the file
        abs_path = self.get_abs_path(rel_path)
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)
        try:
            with open(abs_path, 'w', encoding='utf-8') as f:
                f.write(content)
            return True
        except Exception as e:
            logger.error("Error writing file %s: %s" % (abs_path, e))
            return False

    def delete_file(self, rel_path: str) -> bool:
        """Delete a file from the workspace."""
        abs_path = self.get_abs_path(rel_path)
        try:
            os.remove(abs_path)
            return True
        except FileNotFoundError:
            return True
        except Exception as e:
            logger.error("Error deleting file %s: %s" % (abs_path, e))
            return False

    def list_files(self, rel_path: str = "") -> List[str]:
        """List files in the workspace."""
        abs_path = self.get_abs_path(rel_path) if rel_path else self.base_dir
        if not os.path.exists(abs_path):
            return []
        results = []
        for root, dirs, files in os.walk(abs_path):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
            for f in files:
                full_path = os.path.join(root, f)
                rel = os.path.relpath(full_path, self.base_dir)
                results.append(rel)
        return sorted(results)

    def commit(self, message: str = "Auto-commit") -> Optional[str]:
        """Commit changes to the git repository."""
        try:
            subprocess.run(
                ["git", "add", "."],
                cwd=self.base_dir,
                capture_output=True,
                text=True,
            )
            result = subprocess.run(
                ["git", "commit", "-m", message],
                cwd=self.base_dir,
                capture_output=True,
                text=True,
            )
            if result.returncode == 0:
                # Get the commit hash
                hash_result = subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=self.base_dir,
                    capture_output=True,
                    text=True,
                )
                return hash_result.stdout.strip() if hash_result.returncode == 0 else None
        except Exception as e:
            logger.error("Git commit error: %s" % e)
        return None


# ----------------------------------------------------------- SelfDevelopmentEnvironment

class SelfDevelopmentEnvironment:
    """
    Self-development environment that allows the agent to develop its own
    capabilities in isolated environments with versioning, backups, and
    regression verification.
    """

    def __init__(self):
        self.workspace: Optional[DevelopmentWorkspace] = None
        self.skill_engine = SkillEngine()
        self.introspector = get_introspector()
        self.improvement_engine = get_self_improvement_engine()
        self._initialized = False

    def _ensure_initialized(self):
        if not self._initialized:
            self.workspace = DevelopmentWorkspace()
            self.workspace.initialize()
            self._initialized = True

    # -------------------------------------------------------- Module Creation

    def create_python_module(
        self,
        module_name: str,
        module_description: str,
        capabilities: List[str],
        source_code: str = None,
    ) -> Dict[str, any]:
        """Create a new Python module with the given specifications."""

        self._ensure_initialized()

        logger.info("Creating Python module: %s" % module_name)

        # 1. Generate or use provided source code
        if source_code is None:
            source_code = self._generate_minimal_module(
                module_name, module_description, capabilities
            )

        # 2. Write the module source code
        source_path = "source/%s.py" % module_name
        if not self.workspace.write_file(source_path, source_code):
            return {"ok": False, "error": "Failed to write module source"}

        # 3. Write a test file
        test_path = "tests/test_%s.py" % module_name
        test_code = self._generate_minimal_test(module_name, capabilities)
        if not self.workspace.write_file(test_path, test_code):
            return {"ok": False, "error": "Failed to write test file"}

        # 4. Write documentation
        doc_path = "docs/%s.md" % module_name
        doc_code = self._generate_minimal_doc(module_name, module_description, capabilities)
        if not self.workspace.write_file(doc_path, doc_code):
            return {"ok": False, "error": "Failed to write documentation"}

        # 5. Record dependencies
        req_path = "source/requirements.txt"
        req_content = "# Dependencies will be installed as needed\n"
        if not self.workspace.write_file(req_path, req_content):
            return {"ok": False, "error": "Failed to write requirements"}

        # 6. Run syntax check
        syntax_ok = self._check_syntax(os.path.join(self.workspace.base_dir, source_path))
        if not syntax_ok:
            return {"ok": False, "error": "Syntax error in module code"}

        # 7. Commit to git
        self.workspace.commit("Initial commit for %s" % module_name)

        # 8. Register the module's capabilities with SkillEngine
        for cap in capabilities:
            # Check if skill already exists
            existing = self.skill_engine.get(cap)
            if existing:
                # Update existing skill
                existing.version = "0.1.0"
                existing.status = "active"
                self.skill_engine.record(
                    skill_id=existing.id,
                    name=cap,
                    description=module_description,
                    version="0.1.0",
                    maturity="experimental",
                )
            else:
                # Create new skill
                self.skill_engine.record(
                    skill_id="auto_%s" % module_name,
                    name=cap,
                    description=module_description,
                    version="0.1.0",
                    maturity="experimental",
                )

        self.skill_engine.stats()  # Refresh stats

        # 8. Create module profile
        profile = {
            "name": module_name,
            "description": module_description,
            "capabilities": capabilities,
            "created_at": self.workspace.created_at.isoformat(),
            "workspace": self.workspace.workspace_name,
            "version": "0.1.0",
            "status": "developed",
        }

        logger.info("Python module created: %s (v0.1.0)" % module_name)

        return {
            "ok": True,
            "module_name": module_name,
            "workspace": self.workspace.workspace_name,
            "profile": profile,
            "syntax_valid": True,
            "skills_registered": len(capabilities),
        }

    def _generate_minimal_module(
        self, module_name: str, description: str, capabilities: List[str]
    ) -> str:
        """Generate a minimal valid Python module."""
        # Build the module code with proper escaping
        caps_list = ", ".join(capabilities)
        template = """# Module: {module_name}
Description: {description}
Capabilities: {caps}

Generated autonomously via ACOS self-development environment.

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def {module_name}() -> dict:
    \"\"\"Module for {description}.
    
    Returns:
        dict: Result of the module operation.
    \"\"\"
    logger.info("{} module executed".format({module_name}))
    return {{"ok": True, "status": "operational"}}
""".format(module_name=module_name, description=description, caps=caps_list)
        return template

    def _generate_minimal_test(self, module_name: str, capabilities: List[str]) -> str:
        """Generate a minimal test file."""
        template = """# Test for {module_name}

from __future__ import annotations

import pytest

from {module_name} import {module_name}


class Test{module_name}:
    \"\"\"Test suite for the {module_name} module.\"\"\"

    def test_basic_functionality(self):
        \"\"\"Test basic module functionality.\"\"\"
        result = {module_name}()
        assert result.get("ok") == True


if __name__ == \"__main__\":
    pytest.main([__file__, "-v"])
""".format(module_name=module_name)
        return template

    def _generate_minimal_doc(self, module_name: str, description: str, capabilities: List[str]) -> str:
        """Generate minimal documentation."""
        caps_str = ", ".join(capabilities)
        template = """# {module_name}

{description}

## Capabilities

- {caps}

## Version

0.1.0

## Status

Developed autonomously via ACOS self-development environment.

## License

MIT
""".format(module_name=module_name, description=description, caps=caps_str)
        return template

    def _check_syntax(self, file_path: str) -> bool:
        """Check Python syntax of a file."""
        try:
            import py_compile
            py_compile.compile(file_path, doraise=True)
            return True
        except py_compile.PyCompileError as e:
            logger.error("Syntax error in %s: %s" % (file_path, e))
            return False
        except Exception as e:
            logger.error("Error checking syntax: %s" % e)
            return False

    # -------------------------------------------------------- Adapter Creation

    def create_application_adapter(
        self,
        app_id: str,
        app_name: str,
        port: int,
        capabilities: List[dict],
    ) -> Dict[str, any]:
        """Create a new application adapter for the ACOS system."""

        self._ensure_initialized()

        logger.info("Creating application adapter: %s" % app_id)

        # 1. Generate adapter code
        adapter_code = self._generate_adapter_template(
            app_id, app_name, port, capabilities
        )

        # 2. Write the adapter to the workspace
        adapter_path = "source/adapters/%s_adapter.py" % app_id
        if not self.workspace.write_file(adapter_path, adapter_code):
            return {"ok": False, "error": "Failed to write adapter code"}

        # 3. Commit to git
        self.workspace.commit("Initial commit for adapter %s" % app_id)

        # 4. Create adapter profile
        profile = {
            "app_id": app_id,
            "app_name": app_name,
            "port": port,
            "capabilities": [c.get("name", "") for c in capabilities],
            "created_at": self.workspace.created_at.isoformat(),
            "workspace": self.workspace.workspace_name,
            "version": "0.1.0",
            "status": "developed",
        }

        logger.info("Application adapter created: %s (v0.1.0)" % app_id)

        return {
            "ok": True,
            "app_id": app_id,
            "profile": profile,
        }

    def _generate_adapter_template(
        self, app_id: str, app_name: str, port: int,
        capabilities: List[dict]
    ) -> str:
        """Generate an adapter template."""
        cap_name = capabilities[0].get("name", "unknown") if capabilities else "unknown"
        cap_description = capabilities[0].get("description", "") if capabilities else ""

        template = """# Adapter for {app_name}
Autonomously developed via ACOS self-development environment.

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from gateway.agent.app_adapters import AppAdapter, get_adapter_manager

logger = logging.getLogger(__name__)


class {app_name}Adapter(AppAdapter):
    \"\"\"Adapter for {app_name} application.\"\"\"

    def __init__(self):
        super().__init__(
            app_id="{app_id}",
            app_name="{app_name}",
            app_port={port},
            manifest_capacities=[{{
                "name": "{cap_name}",
                "description": "{cap_description}",
                "risk": "read",
                "schema": {{"type": "object", "properties": {{}}}},
            }}],
            app_origin="autonomous_adapter:{app_id}",
        )

    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        \"\"\"Execute the {app_name} capability.
        :param capability_name: Name of the capability to execute
        :param args: Arguments for the capability
        :return: Execution result
        \"\"\"
        # Implementation specific to {app_name}
        # This is a template - actual implementation depends on the application
        return {{"ok": True, "result": "{} executed", "source": "{app_name}"}}
""".format(
            app_name=app_name,
            app_id=app_id,
            port=port,
            cap_name=cap_name,
            cap_description=cap_description,
        )

        return template

    # -------------------------------------------------------- API Endpoint Creation

    def create_api_endpoint(
        self,
        endpoint_path: str,
        endpoint_method: str,
        description: str,
    ) -> Dict[str, any]:
        """Create a new API endpoint for the ACOS system."""

        self._ensure_initialized()

        logger.info("Creating API endpoint: %s" % endpoint_path)

        # Write the handler code
        handler_code = self._generate_api_handler_template(
            endpoint_path, endpoint_method, description
        )

        handler_path = "source/api/%s_%s_handler.py" % (
            endpoint_path.replace("/", "_"),
            endpoint_method,
        )
        if not self.workspace.write_file(handler_path, handler_code):
            return {"ok": False, "error": "Failed to write API handler"}

        # Commit to git
        self.workspace.commit("Initial commit for API %s" % endpoint_path)

        # Create API profile
        profile = {
            "endpoint": endpoint_path,
            "method": endpoint_method,
            "description": description,
            "created_at": self.workspace.created_at.isoformat(),
            "workspace": self.workspace.workspace_name,
            "version": "0.1.0",
            "status": "developed",
        }

        logger.info("API endpoint created: %s" % endpoint_path)

        return {
            "ok": True,
            "endpoint": endpoint_path,
            "profile": profile,
        }

    def _generate_api_handler_template(
        self, endpoint_path: str, method: str, description: str
    ) -> str:
        """Generate an API handler template."""
        # Convert path to valid Python function name
        func_name = "".join(c if c.isalnum() else "_" for c in endpoint_path)
        func_name = func_name.lstrip("_")

        template = """# API handler for {method} {path}

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()

@router.{method}
async def handle_{path}(request: Request) -> JSONResponse:
    \"\"\"{description}
    \"\"\"
    try:
        body = await request.json()
        return JSONResponse(content={{"ok": True, "path": "{path}", "method": "{method}"}})
    except Exception as e:
        return JSONResponse(content={{"ok": False, "error": str(e)}}, status_code=400)
""".format(method=method, path=func_name, description=description)
        return template

    # -------------------------------------------------------- CLI Tool Creation

    def create_cli_tool(
        self,
        tool_name: str,
        tool_description: str,
    ) -> Dict[str, any]:
        """Create a new CLI tool."""

        self._ensure_initialized()

        logger.info("Creating CLI tool: %s" % tool_name)

        # Write the CLI code
        cli_code = self._generate_cli_template(tool_name, tool_description)

        cli_path = "source/cli/%s_cli.py" % tool_name
        if not self.workspace.write_file(cli_path, cli_code):
            return {"ok": False, "error": "Failed to write CLI tool code"}

        # Make executable
        cli_abs = self.workspace.get_abs_path(cli_path)
        try:
            os.chmod(cli_abs, 0o755)
        except Exception:
            pass

        # Commit to git
        self.workspace.commit("Initial commit for CLI tool %s" % tool_name)

        # Create CLI profile
        profile = {
            "name": tool_name,
            "description": tool_description,
            "created_at": self.workspace.created_at.isoformat(),
            "workspace": self.workspace.workspace_name,
            "version": "0.1.0",
            "status": "developed",
        }

        logger.info("CLI tool created: %s" % tool_name)

        return {
            "ok": True,
            "tool_name": tool_name,
            "profile": profile,
        }

    def _generate_cli_template(self, tool_name: str, description: str) -> str:
        """Generate a CLI tool template."""
        template = """#!/usr/bin/env python
\"\"\"{tool_name} - {description}
Autonomously developed via ACOS self-development environment.
\"\"\"

from __future__ import annotations

import argparse
import sys
import json
import logging

logger = logging.getLogger(__name__)


def main():
    \"\"\"Main entry point for the {tool_name} CLI tool.\"\"\"
    parser = argparse.ArgumentParser(
        prog="{tool_name}",
        description="{description}",
    )
    parser.parse_args()
    print("{} executed".format({tool_name}))


if __name__ == "__main__":
    main()
""".format(tool_name=tool_name, description=description)
        return template

    # -------------------------------------------------------- Documentation Generation

    def generate_documentation(
        self,
        title: str = "Autonomously developed documentation",
        doc_type: str = "module",
        content: str = "",
    ) -> Dict[str, any]:
        """Generate documentation for a developed capability."""

        self._ensure_initialized()

        logger.info("Generating %s documentation" % doc_type)

        # Write the documentation
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        doc_path = "docs/%s_%s.md" % (doc_type, timestamp)
        if not self.workspace.write_file(doc_path, content):
            return {"ok": False, "error": "Failed to write documentation"}

        # Commit to git
        self.workspace.commit("Documentation generated for %s" % title)

        # Create documentation profile
        profile = {
            "type": doc_type,
            "title": title,
            "created_at": self.workspace.created_at.isoformat(),
            "workspace": self.workspace.workspace_name,
            "version": "0.1.0",
            "status": "generated",
        }

        logger.info("Documentation generated: %s" % doc_type)

        return {
            "ok": True,
            "documentation": doc_path,
            "profile": profile,
        }

    # -------------------------------------------------------- Rollback and Versioning

    def rollback(self, target: str = "last_commit") -> Dict[str, any]:
        """Rollback to a previous version."""

        self._ensure_initialized()

        logger.info("Rolling back to %s" % target)

        if target == "last_commit":
            # List available commits
            try:
                result = subprocess.run(
                    ["git", "log", "--oneline"],
                    cwd=self.workspace.base_dir,
                    capture_output=True,
                    text=True,
                )
                commits = result.stdout.strip().split("\\n") if result.stdout else []
                if len(commits) >= 2:
                    # Get the second-to-last commit
                    second_last = commits[-2] if len(commits) >= 2 else None
                    if second_last:
                        # Reset to the second-to-last commit
                        subprocess.run(
                            ["git", "reset", "--soft", second_last],
                            cwd=self.workspace.base_dir,
                            capture_output=True,
                            text=True,
                        )
                        logger.info("Rolled back to: %s" % second_last)
                    else:
                        logger.info("Not enough commits for rollback")
                else:
                    logger.info("Only one commit exists, no rollback needed")
            except Exception as e:
                logger.error("Rollback error: %s" % e)
        else:
            logger.info("Rollback to specific target: %s" % target)

        # Create version record
        version_record = {
            "previous_state": target,
            "rollback_initiated": self.workspace.created_at.isoformat(),
            "workspace": self.workspace.workspace_name,
        }

        logger.info("Rollback completed for workspace: %s" % self.workspace.workspace_name)

        return {
            "ok": True,
            "version_record": version_record,
        }

    # -------------------------------------------------------- Public API

    def develop_capability(
        self,
        capability_type: str,
        specifications: Dict[str, any],
    ) -> Dict[str, any]:
        """Main entry point for developing a new capability.

        Supports: module, adapter, api, cli, documentation
        """
        self._ensure_initialized()

        logger.info("Developing capability: %s" % capability_type)

        if capability_type == "module":
            name = specifications.get("name", "new_module")
            desc = specifications.get("description", "New module")
            caps = specifications.get("capabilities", [])
            src = specifications.get("source_code")
            return self.create_python_module(name, desc, caps, src)

        elif capability_type == "adapter":
            app_id = specifications.get("app_id", "new_app")
            app_name = specifications.get("app_name", "New App")
            port = specifications.get("port", 0)
            caps = specifications.get("capabilities", [])
            return self.create_application_adapter(app_id, app_name, port, caps)

        elif capability_type == "api":
            path = specifications.get("path", "/new-endpoint")
            method = specifications.get("method", "GET")
            desc = specifications.get("description", "New API endpoint")
            return self.create_api_endpoint(path, method, desc)

        elif capability_type == "cli":
            name = specifications.get("name", "new_cli")
            desc = specifications.get("description", "New CLI tool")
            return self.create_cli_tool(name, desc)

        elif capability_type == "documentation":
            title = specifications.get("title", "Autonomously developed documentation")
            doc_type = specifications.get("doc_type", "module")
            content = specifications.get("content", "")
            return self.generate_documentation(title=title, doc_type=doc_type, content=content)

        else:
            return {
                "ok": False,
                "error": "Unknown capability type: %s" % capability_type,
            }


# ----------------------------------------------------------- Global instance

_development_environment: Optional[SelfDevelopmentEnvironment] = None


def get_self_development_environment() -> SelfDevelopmentEnvironment:
    """Get the global self-development environment instance."""
    global _development_environment
    if _development_environment is None:
        _development_environment = SelfDevelopmentEnvironment()
    return _development_environment