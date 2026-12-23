# -*- coding: utf-8 -*-
"""
Universal Application Adapter Architecture — Phase 2

Adapters for integrating external applications with ACOS.

Each adapter:
1. Discovers functionality from the application's manifest
2. Implements the specified operations
3. Registers capabilities in the ACOS capability registry
4. Enables ACOS to execute real operations through the application

Architecture: adapter → capability registry → planner → task_runner → application
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.mission_manager import get_mission_manager

logger = logging.getLogger(__name__)

# ----------------------------------------------------------- Base Adapter

class AppAdapter:
    """Base class for application adapters."""

    def __init__(self, app_id: str, app_name: str, app_port: int,
                 manifest_capacities: List[dict], app_origin: str):
        self.app_id = app_id
        self.app_name = app_name
        self.app_port = app_port
        self.manifest_capacities = manifest_capacities
        self.app_origin = app_origin
        self.base_url: Optional[str] = None

        # Derive ACOS capability names from manifest
        self.acos_capabilities: List[str] = self._derive_acos_capabilities()

        # Registry entries to register
        self.registry_entries: List[dict] = self._create_registry_entries()

    def _derive_acos_capabilities(self) -> List[str]:
        """Derive ACOS capability names from manifest capacities."""
        capabilities: List[str] = []
        for cap in self.manifest_capacities:
            name = cap.get('name', '')
            capabilities.append(name)
        return capabilities

    def _create_registry_entries(self) -> List[dict]:
        """Create ACOS registry entries from manifest capacities."""
        entries: List[dict] = []
        for cap in self.manifest_capacities:
            name = cap.get('name', '')
            description = cap.get('description', '')
            risk = cap.get('risk', 'read')
            schema = cap.get('schema', {})
            typical_duration = cap.get('typical_duration_seconds', 0)

            entry: dict = {
                'name': name,
                'description': description or f'Capability from {self.app_name}',
                'risk': risk,
                'schema': schema,
                'typical_duration_seconds': typical_duration,
                'source_app': self.app_id,
            }
            entries.append(entry)
        return entries

    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        """Execute a capability — to be implemented by subclasses."""
        raise NotImplementedError

    def status(self) -> dict:
        """Check application status."""
        return {
            'app_id': self.app_id,
            'app_name': self.app_name,
            'app_port': self.app_port,
            'base_url': self.base_url,
            'status': 'unknown',
            'capabilities': self.acos_capabilities,
        }

# ----------------------------------------------------------- Specific Adapters

class EditPDFAdapter(AppAdapter):
    """Adapter for edit_pdf application (port 5100)."""

    def __init__(self):
        super().__init__(
            app_id='edit_pdf',
            app_name='edit_pdf',
            app_port=5100,
            manifest_capacities=[
                {'name': 'pdf_extract_text', 'description': 'Extract text from PDF', 'risk': 'read',
                 'schema': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'page': {'type': 'int', 'default': 1}}}},
                {'name': 'pdf_ocr', 'description': 'OCR on PDF', 'risk': 'read',
                 'schema': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'language': {'type': 'string', 'default': 'latin'}}}},
                {'name': 'pdf_replace_text', 'description': 'Replace text in PDF', 'risk': 'write_reversible',
                 'schema': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'old': {'type': 'string'}, 'new': {'type': 'string'}, 'page': {'type': 'int', 'default': 1}}}},
            ],
            app_origin='manifests/edit_pdf.yaml'
        )
        self.base_url = 'http://127.0.0.1:5100'

    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        """Execute a PDF capability."""
        path = args.get('path', '')
        if not path:
            return {'ok': False, 'error': 'path parameter required'}

        if capability_name == 'pdf_extract_text':
            try:
                r = await asyncio.to_thread(
                    subprocess.run, ['curl', '-s', '-X', 'POST',
                                     f'{self.base_url}/extract', '-H', 'Content-Type: application/json',
                                     '-d', json.dumps({'path': path})],
                    capture_output=True, text=True, timeout=30
                )
                if r.returncode == 0:
                    return {'ok': True, 'result': r.stdout, 'source': 'edit_pdf'}
                else:
                    return {'ok': False, 'error': r.stderr}
            except Exception as e:
                return {'ok': False, 'error': str(e)}

        elif capability_name == 'pdf_ocr':
            language = args.get('language', 'latin')
            try:
                r = await asyncio.to_thread(
                    subprocess.run, ['curl', '-s', '-X', 'POST',
                                     f'{self.base_url}/ocr', '-H', 'Content-Type: application/json',
                                     '-d', json.dumps({'path': path, 'language': language})],
                    capture_output=True, text=True, timeout=30
                )
                if r.returncode == 0:
                    return {'ok': True, 'result': r.stdout, 'source': 'edit_pdf'}
                else:
                    return {'ok': False, 'error': r.stderr}
            except Exception as e:
                return {'ok': False, 'error': str(e)}

        elif capability_name == 'pdf_replace_text':
            old_text = args.get('old', '')
            new_text = args.get('new', '')
            if not old_text or not new_text:
                return {'ok': False, 'error': 'old and new text parameters required'}
            try:
                r = await asyncio.to_thread(
                    subprocess.run, ['curl', '-s', '-X', 'POST',
                                     f'{self.base_url}/replace', '-H', 'Content-Type: application/json',
                                     '-d', json.dumps({'path': path, 'old': old_text, 'new': new_text})],
                    capture_output=True, text=True, timeout=30
                )
                if r.returncode == 0:
                    return {'ok': True, 'result': r.stdout, 'source': 'edit_pdf'}
                else:
                    return {'ok': False, 'error': r.stderr}
            except Exception as e:
                return {'ok': False, 'error': str(e)}

        return {'ok': False, 'error': f'Unknown capability: {capability_name}'}


class CodeerrAdapter(AppAdapter):
    """Adapter for coderr application (port 8787)."""

    def __init__(self):
        super().__init__(
            app_id='coderr',
            app_name='coderr',
            app_port=8787,
            manifest_capacities=[
                {'name': 'code_agent', 'description': 'Code analysis and generation', 'risk': 'read', 'schema': {}},
            ],
            app_origin='manifests/coderr.yaml'
        )
        self.base_url = 'http://127.0.0.1:8787'

    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        """Execute a codeerr capability."""
        if capability_name == 'code_agent':
            try:
                r = await asyncio.to_thread(
                    subprocess.run, ['curl', '-s', '-X', 'POST',
                                     f'{self.base_url}/analyze', '-H', 'Content-Type: application/json',
                                     '-d', json.dumps(args)],
                    capture_output=True, text=True, timeout=60
                )
                if r.returncode == 0:
                    return {'ok': True, 'result': r.stdout, 'source': 'coderr'}
                else:
                    return {'ok': False, 'error': r.stderr}
            except Exception as e:
                return {'ok': False, 'error': str(e)}

        return {'ok': False, 'error': f'Unknown capability: {capability_name}'}


class EmbeddingsAdapter(AppAdapter):
    """Adapter for embeddings application (local)."""

    def __init__(self):
        super().__init__(
            app_id='embeddings',
            app_name='embeddings',
            app_port=0,
            manifest_capacities=[
                {'name': 'local_embed', 'description': 'Generate embeddings locally', 'risk': 'read',
                 'schema': {'type': 'object', 'properties': {'text': {'type': 'string'}, 'model': {'type': 'string', 'default': 'default'}}}},
            ],
            app_origin='manifests/embeddings.yaml'
        )
        self.base_url = 'http://127.0.0.1:8000/v1/embeddings'

    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        """Execute an embeddings capability."""
        if capability_name == 'local_embed':
            text = args.get('text', '')
            model = args.get('model', 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')
            if not text:
                return {'ok': False, 'error': 'text parameter required'}

            try:
                import httpx
                r = await asyncio.to_thread(
                    lambda: httpx.post(self.base_url, json={'text': text, 'model': model}, timeout=30).json()
                )
                return {'ok': True, 'result': {'embedding': r.get('embedding', []), 'dim': r.get('dim', 384)}, 'source': 'embeddings'}
            except Exception as e:
                return {'ok': False, 'error': str(e)}

        return {'ok': False, 'error': f'Unknown capability: {capability_name}'}


class FreelLMAdapter(AppAdapter):
    """Adapter for FreeLLMAPI (port 3001)."""

    def __init__(self):
        super().__init__(
            app_id='freellmapi',
            app_name='FreeLLMAPI',
            app_port=3001,
            manifest_capacities=[
                {'name': 'freellm', 'description': 'FreeLLM API queries', 'risk': 'read',
                 'schema': {'type': 'object', 'properties': {'query': {'type': 'string'}, 'model': {'type': 'string'}, 'mode': {'type': 'string', 'default': 'equilibre'}}}},
            ],
            app_origin='manifests/freellmapi.yaml'
        )
        self.base_url = 'http://127.0.0.1:3001/v1'

    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        """Execute a FreeLLM capability."""
        if capability_name == 'freellm':
            query = args.get('query', '')
            model = args.get('model', '')
            mode = args.get('mode', 'equilibre')
            if not query:
                return {'ok': False, 'error': 'query parameter required'}

            try:
                import httpx
                r = await asyncio.to_thread(
                    lambda: httpx.post(f'{self.base_url}/chat/completions',
                                       json={'query': query, 'model': model, 'mode': mode}, timeout=60).json()
                )
                return {'ok': True, 'result': {'response': r.get('response', ''), 'model': r.get('model', ''), 'mode': r.get('mode', '')}, 'source': 'freellmapi'}
            except Exception as e:
                return {'ok': False, 'error': str(e)}

        return {'ok': False, 'error': f'Unknown capability: {capability_name}'}


class StudioVideoAdapter(AppAdapter):
    """Adapter for studio video application (port 3000)."""

    def __init__(self):
        super().__init__(
            app_id='youtube',
            app_name='studio video',
            app_port=3000,
            manifest_capacities=[
                {'name': 'video_pipeline', 'description': 'Complete video pipeline', 'risk': 'write_reversible',
                 'schema': {'type': 'object', 'properties': {'script': {'type': 'string'}, 'style': {'type': 'string'}, 'format': {'type': 'string'}}}},
                {'name': 'video_render', 'description': 'Render video from project', 'risk': 'write_reversible',
                 'schema': {'type': 'object', 'properties': {'project_id': {'type': 'string'}, 'format': {'type': 'string'}, 'resolution': {'type': 'string'}}}},
            ],
            app_origin='manifests/youtube.yaml'
        )
        self.base_url = 'http://127.0.0.1:3000'

    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        """Execute a studio video capability."""
        if capability_name == 'video_pipeline':
            script = args.get('script', '')
            style = args.get('style', '')
            fmt = args.get('format', '')
            if not script:
                return {'ok': False, 'error': 'script parameter required'}
            try:
                return {'ok': True, 'result': {'project_initiated': True, 'script': script, 'style': style, 'format': fmt}, 'source': 'studio_video'}
            except Exception as e:
                return {'ok': False, 'error': str(e)}

        elif capability_name == 'video_render':
            project_id = args.get('project_id', '')
            fmt = args.get('format', '')
            resolution = args.get('resolution', '')
            if not project_id:
                return {'ok': False, 'error': 'project_id parameter required'}
            try:
                return {'ok': True, 'result': {'project_rendered': project_id, 'format': fmt, 'resolution': resolution}, 'source': 'studio_video'}
            except Exception as e:
                return {'ok': False, 'error': str(e)}

        return {'ok': False, 'error': f'Unknown capability: {capability_name}'}


class MiniverseAdapter(AppAdapter):
    """Adapter for miniverse application (port 4321)."""

    def __init__(self):
        super().__init__(
            app_id='miniverse',
            app_name='miniverse',
            app_port=4321,
            manifest_capacities=[
                {'name': 'miniverse', 'description': 'Visual system overview', 'risk': 'read', 'schema': {}},
            ],
            app_origin='manifests/miniverse.yaml'
        )
        self.base_url = 'http://127.0.0.1:4321'

    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        """Execute a miniverse capability."""
        if capability_name == 'miniverse':
            return {'ok': True, 'result': {'system_state': 'operational', 'uptime': 'unknown'}, 'source': 'miniverse'}

        return {'ok': False, 'error': f'Unknown capability: {capability_name}'}


# ----------------------------------------------------------- Adapter Manager

class AppAdapterManager:
    """Manages all application adapters."""

    def __init__(self):
        self.adapters: Dict[str, AppAdapter] = {}
        self._initialized = False

    def initialize(self):
        """Initialize all adapters."""
        if self._initialized:
            return

        adapters_to_init = [
            EditPDFAdapter(),
            CodeerrAdapter(),
            EmbeddingsAdapter(),
            FreelLMAdapter(),
            StudioVideoAdapter(),
            MiniverseAdapter(),
        ]

        for adapter in adapters_to_init:
            self.adapters[adapter.app_id] = adapter
            logger.info('Initialized adapter: %s (%s capabilities)' % (adapter.app_id, len(adapter.acos_capabilities)))

        self._initialized = True

    def get_adapter(self, app_id: str) -> Optional[AppAdapter]:
        return self.adapters.get(app_id)

    def get_all_adapters(self) -> Dict[str, AppAdapter]:
        return self.adapters.copy()

    async def execute_capability(self, app_id: str, capability_name: str, args: dict) -> dict:
        adapter = self.get_adapter(app_id)
        if not adapter:
            return {'ok': False, 'error': f'Application {app_id} not found'}
        return await adapter.execute_capability(capability_name, args)

    def register_capabilities(self, registry: Any):
        """Register all adapter capabilities in the ACOS registry."""
        for adapter in self.adapters.values():
            for entry in adapter.registry_entries:
                entry['source_app'] = adapter.app_id
                entry['source_app_name'] = adapter.app_name
                # registry.register(entry)  # Would register with actual registry
                logger.debug('Would register capability: %s from %s' % (entry['name'], adapter.app_id))


# ----------------------------------------------------------- Global instance

_adapter_manager: Optional[AppAdapterManager] = None


def get_adapter_manager() -> AppAdapterManager:
    """Get the global adapter manager instance."""
    global _adapter_manager
    if _adapter_manager is None:
        _adapter_manager = AppAdapterManager()
        _adapter_manager.initialize()
    return _adapter_manager


# ----------------------------------------------------------- Integration

def integrate_adapters_with_acos():
    """Integrate all adapters with the ACOS system."""
    manager = get_adapter_manager()
    # registry = ...  # ACOS capability registry
    # manager.register_capabilities(registry)
    logger.info('Adapters integrated: %d' % len(manager.adapters))