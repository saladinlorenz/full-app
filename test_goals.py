import sys, os
sys.path.insert(0, '.')

from gateway.agent.autonomous_goal_system import create_operational_goal, update_global_goal_progress, detect_global_conflicts, get_next_priority_goal, GoalHierarchy
from gateway.agent.sovereign_core import get_sovereign_core

# Test goal system
core = get_sovereign_core()

# Create goals
print('=== TEST: Creation d\\'objectifs ===')
goal1 = create_operational_goal('Extract text from PDF', priority=3, deadline='2026-12-31', constraints={'tool': 'pdf'}, success_criteria=['text extracted', 'format preserved'])
goal2 = create_operational_goal('Summarize renewable energy', priority=5, constraints={'topic': 'energy'}, success_criteria=['summary accurate', 'concise'])
goal3 = create_operational_goal('Code a Python function', priority=2, constraints={'language': 'python'}, success_criteria=['function works', 'tested'])

print('Goal 1 - Extract text from PDF:')
print('  Priority: %d' % goal1.priority)
print('  ID: %s' % goal1.id)
print('  Success criteria: %s' % goal1.success_criteria)

print()
print('Goal 2 - Summarize renewable energy:')
print('  Priority: %d' % goal2.priority)
print('  ID: %s' % goal2.id)

print()
print('Goal 3 - Code a Python function:')
print('  Priority: %d' % goal3.priority)
print('  ID: %s' % goal3.id)

# Test priority ordering
print()
print('=== TEST: Prioritization ===')
hierarchy = GoalHierarchy(core)
hierarchy._goals[goal1.id] = goal1
hierarchy._goals[goal2.id] = goal2
hierarchy._goals[goal3.id] = goal3

active = hierarchy.prioritize_goals()
print('Goals prioritized:')
for g in active:
    print('  Priority %d: %s' % (g.priority, g.description))

# Test progress update
print()
print('=== TEST: Progress Update ===')
hierarchy.update_goal_progress(goal1.id, 0.5)
print('Progress for goal1 set to 0.5')

hierarchy.update_goal_progress(goal1.id, 1.0, status='completed')
print('Progress for goal1 set to 1.0 with status completed')

# Test conflict detection
print()
print('=== TEST: Conflits ===')
conflicts = hierarchy.detect_conflicts()
print('Conflicts detected: %d' % len(conflicts))
for c in conflicts:
    print('  - %s vs %s (constraint: %s)' % (c['goal_id_1'], c['goal_id_2'], c['conflicting_constraint']))

# Test next goal
print()
print('=== TEST: Next Goal ===')
next_goal = hierarchy.get_next_goal()
if next_goal:
    print('Next priority goal: %s (priority=%d)' % (next_goal.description, next_goal.priority))
else:
    print('No active goals available')

# Test goal listing
print()
print('=== TEST: Listing Goals ===')
all_goals = hierarchy.list_goals()
print('Total goals in hierarchy: %d' % len(all_goals))
for g in all_goals:
    print('  - %s (status=%s, priority=%d)' % (g.description, g.status, g.priority))

print()
print('=== OBJECTIFS: OPERATIONNEL ===')
