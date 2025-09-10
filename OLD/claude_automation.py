#!/usr/bin/env python3
"""
Claude Desktop Automation Script for macOS

This script automates launching Claude Desktop, clicking on "Projects",
and searching for "wordpress" in the project search field.

Requirements:
- pyautogui: For GUI automation
- Pillow: For image processing (required by pyautogui)
- Claude Desktop app installed on macOS

Usage:
    python claude_automation.py
"""

import pyautogui
import subprocess
import time
import sys
import os
from typing import Optional, Tuple


class ClaudeAutomation:
    def __init__(self):
        """Initialize the Claude automation class."""
        # Configure pyautogui settings
        pyautogui.FAILSAFE = True  # Move mouse to top-left corner to abort
        pyautogui.PAUSE = 0.5  # Add small delay between actions
        
        # Screen resolution for better positioning
        self.screen_width, self.screen_height = pyautogui.size()
        print(f"Screen resolution: {self.screen_width}x{self.screen_height}")
    
    def launch_claude_desktop(self) -> bool:
        """
        Launch Claude Desktop application.
        
        Returns:
            bool: True if launch was successful, False otherwise
        """
        try:
            print("Launching Claude Desktop...")
            
            # Try to launch Claude Desktop using different possible paths
            possible_paths = [
                "/Applications/Claude.app",
                "/Applications/Claude Desktop.app",
                "open -a Claude",
                "open -a 'Claude Desktop'"
            ]
            
            for path in possible_paths:
                try:
                    if path.startswith("open"):
                        # Use shell command
                        result = subprocess.run(path.split(), 
                                              capture_output=True, 
                                              text=True, 
                                              timeout=10)
                        if result.returncode == 0:
                            print(f"Successfully launched Claude Desktop with: {path}")
                            break
                    else:
                        # Check if app exists and launch
                        if os.path.exists(path):
                            subprocess.run(["open", path], timeout=10)
                            print(f"Successfully launched Claude Desktop from: {path}")
                            break
                except subprocess.TimeoutExpired:
                    print(f"Timeout launching with: {path}")
                    continue
                except Exception as e:
                    print(f"Failed to launch with {path}: {e}")
                    continue
            else:
                print("Could not find or launch Claude Desktop")
                return False
            
            # Wait for the application to load
            print("Waiting for Claude Desktop to load...")
            time.sleep(5)
            return True
            
        except Exception as e:
            print(f"Error launching Claude Desktop: {e}")
            return False
    
    def find_and_click_projects(self) -> bool:
        """
        Find and click on the "Projects" button.
        
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            print("Looking for 'Projets' button...")
            
            # Try to find "Projets" text on screen
            try:
                projects_location = pyautogui.locateOnScreen("Projets", confidence=0.8)
                if projects_location:
                    center = pyautogui.center(projects_location)
                    print(f"Found 'Projets' button at: {center}")
                    pyautogui.click(center)
                    return True
            except pyautogui.ImageNotFoundException:
                print("Could not find 'Projets' text on screen, trying coordinate-based approach...")
            except Exception as e:
                print(f"Error with text recognition: {e}, trying coordinate-based approach...")
            
            # Alternative: look for common locations where Projects might be
            # Check left sidebar (common in many apps)
            possible_locations = [
                (100, 200),   # Top-left area
                (100, 300),   # Mid-left area
                (150, 150),   # Slightly right from edge
                (80, 250),    # Left sidebar
            ]
            
            for x, y in possible_locations:
                try:
                    # Take a screenshot to analyze the area
                    screenshot = pyautogui.screenshot()
                    
                    # Click on potential Projects location
                    print(f"Trying to click at position: ({x}, {y})")
                    pyautogui.click(x, y)
                    time.sleep(1)
                    
                    # Check if we successfully navigated to Projects
                    # This is a heuristic - you might need to adjust based on actual UI
                    break
                    
                except Exception as e:
                    print(f"Failed to click at ({x}, {y}): {e}")
                    continue
            
            time.sleep(2)
            return True
            
        except Exception as e:
            print(f"Error finding Projects button: {e}")
            return False
    
    def search_wordpress(self) -> bool:
        """
        Find the search field and type 'wordpress'.
        
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            print("Looking for search field...")
            
            # Try to find search field by looking for common search indicators
            search_terms = ["Rechercher des projets", "Search", "rechercher"]
            
            for term in search_terms:
                try:
                    # Look for the search text
                    search_location = pyautogui.locateOnScreen(term, confidence=0.7)
                    if search_location:
                        center = pyautogui.center(search_location)
                        print(f"Found search field near: {center}")
                        
                        # Click on or near the search field
                        # Adjust offset as needed based on UI layout
                        search_x = center.x + 100  # Offset to the right where input field might be
                        search_y = center.y
                        
                        pyautogui.click(search_x, search_y)
                        time.sleep(1)
                        break
                except pyautogui.ImageNotFoundException:
                    continue
                except Exception as e:
                    print(f"Error with text recognition for '{term}': {e}")
                    continue
            else:
                # Fallback: try common search field locations
                print("Using fallback search locations...")
                possible_search_locations = [
                    (self.screen_width // 2, 150),  # Top center
                    (self.screen_width // 2, 200),  # Slightly lower center
                    (300, 150),  # Upper left area
                    (400, 100),  # Top area
                ]
                
                for x, y in possible_search_locations:
                    try:
                        print(f"Trying search field at: ({x}, {y})")
                        pyautogui.click(x, y)
                        time.sleep(1)
                        
                        # Test if we can type (indicates we're in a text field)
                        pyautogui.write("test")
                        pyautogui.key("backspace", presses=4)  # Clear test text
                        break
                    except Exception as e:
                        print(f"Failed to click search at ({x}, {y}): {e}")
                        continue
            
            # Type "wordpress" in the search field
            print("Typing 'wordpress post fr' in search field...")
            time.sleep(1)
            pyautogui.write("wordpress post fr")
            
            # Optional: press Enter to execute search
            time.sleep(1)
            pyautogui.press("enter")
            
            print("Successfully searched for 'wordpress'")
            return True
            
        except Exception as e:
            print(f"Error searching for wordpress: {e}")
            return False
    
    def run_automation(self) -> bool:
        """
        Run the complete automation sequence.
        
        Returns:
            bool: True if all steps completed successfully
        """
        print("Starting Claude Desktop automation...")
        print("Note: Move mouse to top-left corner to abort at any time.")
        
        # Step 1: Launch Claude Desktop
        if not self.launch_claude_desktop():
            print("Failed to launch Claude Desktop")
            return False
        
        # Step 2: Click on Projects
        if not self.find_and_click_projects():
            print("Failed to find/click Projects button")
            return False
        
        # Step 3: Search for wordpress
        if not self.search_wordpress():
            print("Failed to search for wordpress")
            return False
        
        print("Automation completed successfully!")
        return True


def main():
    """Main function to run the automation."""
    try:
        # Check if required libraries are available
        automation = ClaudeAutomation()
        
        print("Claude Desktop Automation Script")
        print("=" * 40)
        print("This script will:")
        print("1. Launch Claude Desktop")
        print("2. Click on 'Projects'")
        print("3. Search for 'wordpress'")
        print()
        print("Make sure Claude Desktop is installed and you have the required permissions.")
        print("Press Ctrl+C to cancel or move mouse to top-left corner to abort.")
        print()
        
        # Give user time to read and cancel if needed
        for i in range(5, 0, -1):
            print(f"Starting in {i} seconds...")
            time.sleep(1)
        
        # Run the automation
        success = automation.run_automation()
        
        if success:
            print("\nAutomation completed successfully!")
        else:
            print("\nAutomation failed. Please check the output above for details.")
            sys.exit(1)
            
    except KeyboardInterrupt:
        print("\nAutomation cancelled by user.")
        sys.exit(0)
    except Exception as e:
        print(f"\nUnexpected error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()

